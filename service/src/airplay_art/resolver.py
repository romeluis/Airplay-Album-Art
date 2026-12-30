"""Artwork resolution: cache -> native (device) / online lookup race.

See design.md "Artwork pipeline". Never raises: an unusable source just means
the next one is tried, and None means nothing had artwork.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from pyatv import interface

from .art import ProcessedArt, process_artwork
from .cache import ArtCache
from .lookup import fetch_supplementary_artwork

log = logging.getLogger(__name__)

# Native artwork often lags the track-change push by a moment, so it is
# retried; most arrives within a second, after which the lookup joins in.
_ART_ATTEMPTS = 4
_ART_RETRY_DELAY = 1.5
_LOOKUP_DELAY = 1.0

# Returns the device's artwork bytes for the wanted track, or None (not there
# yet, or no device currently reports that track).
NativeFetch = Callable[[], Awaitable[bytes | None]]


class ArtResolver:
    def __init__(self, cache: ArtCache | None = None) -> None:
        self._cache = cache

    async def resolve(
        self, ps: interface.Playing, native: NativeFetch
    ) -> tuple[ProcessedArt | None, str]:
        """Returns (art, source); art is None when every source failed."""
        cache_key = ArtCache.key_for(ps) if self._cache else None
        if self._cache and cache_key:
            art = await asyncio.to_thread(self._cache.get, cache_key)
            if art is not None:
                return art, "cache"

        art, source = await self._race(ps, native)
        if art is not None and self._cache and cache_key:
            await asyncio.to_thread(self._cache.put, cache_key, art)
        return art, source

    async def _race(
        self, ps: interface.Playing, native: NativeFetch
    ) -> tuple[ProcessedArt | None, str]:
        tasks = {asyncio.create_task(self._native(native)): "native"}
        try:
            await asyncio.wait(tasks, timeout=_LOOKUP_DELAY)
            if not any(task.done() and task.result() for task in tasks):
                tasks[asyncio.create_task(self._lookup(ps))] = "lookup"
            pending = set(tasks)
            while pending:
                _, pending = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                for task, source in tasks.items():  # native first on a tie
                    if task.done() and task.result() is not None:
                        return task.result(), source
            return None, "none"
        finally:
            for task in tasks:
                task.cancel()

    async def _native(self, fetch: NativeFetch) -> ProcessedArt | None:
        for attempt in range(_ART_ATTEMPTS):
            if attempt:
                await asyncio.sleep(_ART_RETRY_DELAY)
            try:
                art = await _process(await fetch())
            except Exception as exc:
                log.debug("native artwork attempt %d failed: %r", attempt + 1, exc)
                continue
            if art is not None:
                return art
        return None

    async def _lookup(self, ps: interface.Playing) -> ProcessedArt | None:
        try:
            return await _process(await fetch_supplementary_artwork(ps))
        except Exception as exc:
            log.warning("supplementary artwork failed: %r", exc)
            return None


async def _process(raw: bytes | None) -> ProcessedArt | None:
    return await asyncio.to_thread(process_artwork, raw) if raw else None
