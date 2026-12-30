"""Speaker monitoring and arbitration. See design.md "Discovery & monitoring".

DeviceMonitor: one supervised pyatv connection per HomePod/HomeView (reconnects
with backoff forever). Coordinator: collects push updates from all monitors,
decides the active source, drives the Broadcaster.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

import pyatv
from pyatv import interface
from pyatv.const import DeviceState, MediaType, Protocol
from pyatv.settings import MrpTunnel
from pyatv.storage.file_storage import FileStorage

from .art import NOTE_ART, ProcessedArt
from .cache import ArtCache
from .devices import CREDENTIALS_PATH, is_homeview, normalize_id
from .next_track import fetch_next_track
from .resolver import ArtResolver, NativeFetch
from .server import DEFAULT_FADE_MS, Broadcaster

log = logging.getLogger(__name__)

_SCAN_TIMEOUT = 5
_MAX_BACKOFF = 30
_PUSH_RESTART_DELAY = 5
_UNPAIRED_RECHECK = 60

# Devices briefly report Idle/Loading/empty metadata between tracks; keep the
# display up through gaps shorter than this. A real pause is immediate.
_GAP_HOLD = 3.0

# Grouped devices start within moments of each other. A later start in the same
# group with another track means the grouping we know of is outdated.
_GROUP_START_SKEW = 5.0

# Automix: a blend this short is a seek or a glitch, one this long is not a
# blend (e.g. a podcast sped up to 1.5x also has a playback rate other than 1).
_MIX_CONFIRM = 0.4
_MIX_MAX = 25.0

# Crossfade lengths, executed by the firmware.
_FADE_MIX_MS = 8000  # incoming cover known while the blend is running
_FADE_AFTER_MIX_MS = 2000  # incoming cover only known once the blend is over

# Keep showing the previous cover this long before the loading animation.
_SPINNER_DELAY = 2.5
# After showing the placeholder, try again (network hiccups).
_ART_RETRY_DELAYS = (10, 30)


class DeviceMonitor(interface.PushListener, interface.DeviceListener):
    """Keeps one speaker connected and forwards its push updates."""

    def __init__(
        self,
        identifiers: set[str],
        name: str,
        coordinator: "Coordinator",
        credentials: str | None = None,
    ) -> None:
        self.identifiers = identifiers  # as pyatv spells them, for scanning
        self.name = name
        self.atv: interface.AppleTV | None = None
        self._coordinator = coordinator
        self._credentials = credentials
        self._disconnected = asyncio.Event()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"monitor-{self.name}")

    async def _run(self) -> None:
        backoff = 1
        reported = False  # one log line per outage, not one per attempt
        while True:
            try:
                atv = await self._connect()
            except asyncio.CancelledError:
                raise
            except _NotPaired:
                if not reported:
                    log.warning(
                        "%s: needs pairing before it can be monitored; run: uv run airplay-art pair",
                        self.name,
                    )
                reported = True
                await asyncio.sleep(_UNPAIRED_RECHECK)
                continue
            except Exception as exc:
                log.log(
                    logging.DEBUG if reported else logging.WARNING,
                    "%s: connect failed (%s), retrying", self.name, exc,
                )
                reported = True
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _MAX_BACKOFF)
                continue

            backoff = 1
            reported = False
            self.atv = atv
            self._disconnected.clear()
            # pyatv holds listeners by weakref; `self` outlives the connection.
            atv.listener = self
            atv.push_updater.listener = self
            atv.push_updater.start()
            log.info("%s: connected", self.name)

            await self._disconnected.wait()
            self.atv = None
            try:
                atv.close()
            except Exception:
                pass
            self._coordinator.on_disconnect(self)
            log.info("%s: connection lost, reconnecting", self.name)

    async def _connect(self) -> interface.AppleTV:
        loop = asyncio.get_running_loop()
        confs = await pyatv.scan(loop, identifier=set(self.identifiers), timeout=_SCAN_TIMEOUT)
        if not confs:
            raise RuntimeError("not found on network")
        conf = confs[0]

        # Re-read every time so a pairing made meanwhile is picked up. The
        # service only reads this file; pairing.py writes it.
        storage = FileStorage(str(CREDENTIALS_PATH), loop)
        await storage.load()
        settings = (await storage.get_settings(conf)).protocols.airplay
        if self._credentials:
            settings.credentials = self._credentials
        if is_homeview(conf):
            if not settings.credentials:
                raise _NotPaired
            # pyatv only knows that Apple TVs and HomePods report now-playing.
            settings.mrp_tunnel = MrpTunnel.Force
        return await pyatv.connect(conf, loop, storage=storage)

    # -- interface.PushListener ------------------------------------------------

    def playstatus_update(self, updater, playstatus: interface.Playing) -> None:
        self._coordinator.on_playstatus(self, playstatus)

    def playstatus_error(self, updater, exception: Exception) -> None:
        log.warning("%s: push update error (%s), restarting push updates", self.name, exception)
        loop = asyncio.get_running_loop()
        loop.call_later(_PUSH_RESTART_DELAY, self._restart_push, updater)

    def _restart_push(self, updater) -> None:
        if self.atv is None:  # reconnect already in progress
            return
        try:
            updater.start()
        except Exception as exc:
            log.warning("%s: could not restart push updates: %s", self.name, exc)
            self._disconnected.set()

    # -- interface.DeviceListener ----------------------------------------------

    def connection_lost(self, exception: Exception) -> None:
        self._disconnected.set()

    def connection_closed(self) -> None:
        self._disconnected.set()


class _NotPaired(Exception):
    pass


@dataclass
class _DeviceEntry:
    monitor: DeviceMonitor
    groups: set[str] = field(default_factory=set)
    # Last music sample; None when the device is not playing music.
    playing: interface.Playing | None = None
    sampled_at: float = 0.0  # when `playing.position` was current
    started_at: float = 0.0  # last transition to playing
    normal_key: str | None = None  # last track seen at normal speed
    mixing: bool = False
    gap_timer: asyncio.TimerHandle | None = None
    mix_timer: asyncio.TimerHandle | None = None


class Coordinator:
    """Arbitrates the active source across all speakers and emits updates."""

    def __init__(self, broadcaster: Broadcaster, cache: ArtCache | None = None) -> None:
        self._broadcaster = broadcaster
        self._resolver = ArtResolver(cache)
        self._devices: list[_DeviceEntry] = []
        self._active: _DeviceEntry | None = None
        self._art_key: str | None = None  # track whose artwork was last resolved
        self._art_task: asyncio.Task | None = None
        self._art_pending = False  # clients show a loading animation
        self._art_missing = False  # the placeholder is showing
        self._current_art: ProcessedArt | None = None  # artwork of _art_key
        self._mixing = False
        self._mix_task: asyncio.Task | None = None
        self._fade_ms = DEFAULT_FADE_MS

    # -- device registry ---------------------------------------------------------

    def add_device(
        self,
        identifiers: set[str],
        name: str,
        credentials: str | None = None,
        groups: set[str] | None = None,
    ) -> None:
        """Start monitoring a device, or refresh what is known about it."""
        wanted = {normalize_id(i) for i in identifiers}
        for entry in self._devices:
            if wanted & {normalize_id(i) for i in entry.monitor.identifiers}:
                entry.monitor.identifiers |= identifiers
                if groups is not None and groups != entry.groups:
                    entry.groups = groups
                    self._recompute()
                return
        log.info("monitoring: %s (%s)", name, ", ".join(sorted(identifiers)))
        monitor = DeviceMonitor(set(identifiers), name, self, credentials)
        self._devices.append(_DeviceEntry(monitor=monitor, groups=groups or set()))
        monitor.start()

    def _entry(self, monitor: DeviceMonitor) -> _DeviceEntry:
        return next(e for e in self._devices if e.monitor is monitor)

    # -- device events -----------------------------------------------------------

    def on_playstatus(self, monitor: DeviceMonitor, ps: interface.Playing) -> None:
        entry = self._entry(monitor)
        log.info(
            "%s: %s [%s] — %s / %s / %s (%s/%ss)",
            monitor.name, ps.device_state.name, ps.media_type.name,
            ps.title, ps.artist, ps.album, ps.position, ps.total_time,
        )
        if _is_playing(ps):
            _cancel(entry, "gap_timer")
            now = time.monotonic()
            if entry.playing is None:
                entry.started_at = now
            entry.playing = ps
            entry.sampled_at = now
            self._track_mix(entry, ps.device_state == DeviceState.Seeking)
        elif entry.playing is not None:
            if _is_gap(ps):
                if entry.gap_timer is None:
                    entry.gap_timer = asyncio.get_running_loop().call_later(
                        _GAP_HOLD, self._stop_entry, entry
                    )
                return  # keep showing the last track
            self._clear_entry(entry)
        self._recompute()

    def on_disconnect(self, monitor: DeviceMonitor) -> None:
        self._stop_entry(self._entry(monitor))

    def _clear_entry(self, entry: _DeviceEntry) -> None:
        _cancel(entry, "gap_timer")
        self._track_mix(entry, False)
        entry.playing = None
        entry.normal_key = None

    def _stop_entry(self, entry: _DeviceEntry) -> None:
        self._clear_entry(entry)
        self._recompute()

    # -- mixing ------------------------------------------------------------------

    def _track_mix(self, entry: _DeviceEntry, off_speed: bool) -> None:
        """Automix changes the playback rate, which pyatv reports as Seeking."""
        if not off_speed:
            _cancel(entry, "mix_timer")
            entry.mixing = False
            entry.normal_key = _track_key(entry.playing) if entry.playing else None
        elif entry.mix_timer is None and _track_key(entry.playing) == entry.normal_key:
            entry.mix_timer = asyncio.get_running_loop().call_later(
                _MIX_CONFIRM, self._set_entry_mixing, entry, True
            )

    def _set_entry_mixing(self, entry: _DeviceEntry, mixing: bool) -> None:
        entry.mixing = mixing
        if mixing:
            # Stays set (expired) until normal speed, so a mix is not re-armed.
            entry.mix_timer = asyncio.get_running_loop().call_later(
                _MIX_MAX, self._set_entry_mixing, entry, False
            )
        self._recompute()

    def _start_mix(self, entry: _DeviceEntry) -> None:
        log.info("%s: mixing into the next track", entry.monitor.name)
        self._mixing = True
        self._fade_ms = _FADE_MIX_MS
        self._mix_task = asyncio.create_task(self._show_next(entry))

    def _end_mix(self) -> None:
        self._mixing = False
        self._fade_ms = DEFAULT_FADE_MS
        if self._mix_task is not None:
            self._mix_task.cancel()
            self._mix_task = None

    async def _show_next(self, entry: _DeviceEntry) -> None:
        """During a mix, send the incoming track's cover if it can be known."""
        atv = entry.monitor.atv
        upcoming = await fetch_next_track(atv) if atv is not None else None
        if upcoming is None:
            log.info("%s: next track not available", entry.monitor.name)
            return

        async def native() -> bytes | None:
            return upcoming.artwork

        art, source = await self._resolver.resolve(upcoming.playing, native)
        log.info(
            "%s: next up %s / %s (source=%s)",
            entry.monitor.name, upcoming.playing.title, upcoming.playing.artist, source,
        )
        if art is not None:
            self._publish_art(art)

    # -- arbitration -------------------------------------------------------------

    def _pick_active(self) -> _DeviceEntry | None:
        """Most recently started device, without hopping between devices that
        play the same thing (stereo pairs, speaker groups)."""
        playing = [e for e in self._devices if e.playing is not None]
        if not playing:
            return None
        newest = max(playing, key=lambda e: e.started_at)
        active = self._active
        if active is None or active.playing is None:
            return newest
        if _track_key(active.playing) == _track_key(newest.playing):
            return active
        if (
            active.groups & newest.groups
            and newest.started_at - active.started_at < _GROUP_START_SKEW
        ):
            return active
        return newest

    def _recompute(self) -> None:
        was_idle = self._active is None
        active = self._pick_active()
        if active is None:
            if not was_idle:
                log.info("idle: nothing playing")
            self._go_idle()
            return
        if active is not self._active:
            log.info("active source: %s", active.monitor.name)
            self._active = active

        ps = active.playing
        assert ps is not None
        key = _track_key(ps)
        if key != self._art_key:
            was_mixing = self._mixing
            self._end_mix()
            active.mixing = False  # the blend is over once the new track shows
            self._fade_ms = _FADE_AFTER_MIX_MS if was_mixing else DEFAULT_FADE_MS
            self._art_key = key
            self._current_art = None
            if self._art_task is not None:
                self._art_task.cancel()
            # Coming from black there is no previous cover to keep showing.
            self._art_pending = self._art_pending or was_idle
            self._art_task = asyncio.create_task(self._fetch_art(key, ps))
        elif active.mixing and not self._mixing:
            self._start_mix(active)
        elif self._mixing and not active.mixing:
            # Back to normal speed on the same track: undo an early next cover.
            self._end_mix()
            if self._current_art is not None:
                self._publish_art(self._current_art)
        self._emit_state()

    def _go_idle(self) -> None:
        self._active = None
        if self._mixing:
            self._end_mix()
            if self._current_art is not None:  # may be showing the next cover
                self._broadcaster.set_art(self._current_art)
        if self._art_missing:
            self._art_key = None  # playing it again deserves a fresh try
        self._broadcaster.set_state(playing=False)

    def _emit_state(self) -> None:
        entry = self._active
        if entry is None or entry.playing is None:
            return
        ps = entry.playing
        duration = float(ps.total_time or 0)
        position = float(ps.position or 0) + (time.monotonic() - entry.sampled_at)
        if duration > 0:
            position = min(position, duration)
        self._broadcaster.set_state(
            playing=True,
            position=position,
            duration=duration,
            art_pending=self._art_pending,
            mixing=self._mixing,
            fade_ms=self._fade_ms,
        )

    # -- artwork -----------------------------------------------------------------

    def _publish_art(self, art: ProcessedArt) -> None:
        self._emit_state()  # fade_ms must arrive before the art it applies to
        self._broadcaster.set_art(art)
        self._emit_state()  # new art_id/separator

    def _show_spinner(self) -> None:
        self._art_pending = True
        self._emit_state()

    async def _native_art(self, key: str) -> bytes | None:
        """Artwork bytes from any connected device reporting this track."""
        entries = [e for e in self._devices if e.playing and _track_key(e.playing) == key]
        entries.sort(key=lambda e: e is not self._active)
        for entry in entries:
            if entry.monitor.atv is None:
                continue
            try:
                info = await entry.monitor.atv.metadata.artwork(width=256, height=256)
            except Exception as exc:
                log.debug("%s: no artwork: %r", entry.monitor.name, exc)
                continue
            if info is not None and info.bytes:
                return info.bytes
        return None

    async def _fetch_art(self, key: str, ps: interface.Playing) -> None:
        async def native() -> bytes | None:
            return await self._native_art(key)

        spinner = asyncio.get_running_loop().call_later(_SPINNER_DELAY, self._show_spinner)
        try:
            art, source = await self._resolve(ps, native)
        finally:
            spinner.cancel()
        self._finish_art(ps, art, source)

        for delay in _ART_RETRY_DELAYS:
            if art is not None:
                return
            await asyncio.sleep(delay)
            art, source = await self._resolve(ps, native)
            if art is not None:
                self._finish_art(ps, art, source)

    async def _resolve(
        self, ps: interface.Playing, native: NativeFetch
    ) -> tuple[ProcessedArt | None, str]:
        try:
            return await self._resolver.resolve(ps, native)
        except Exception:  # must never leave the loading animation running
            log.exception("artwork resolution failed")
            return None, "none"

    def _finish_art(self, ps: interface.Playing, art: ProcessedArt | None, source: str) -> None:
        self._art_pending = False
        self._art_missing = art is None
        self._current_art = art or NOTE_ART  # the placeholder is never cached
        log.info(
            "artwork for %s / %s: %s (source=%s, separator=%s)",
            ps.title, ps.artist, self._current_art.art_id, source, self._current_art.separator,
        )
        self._publish_art(self._current_art)


def _cancel(entry: _DeviceEntry, timer: str) -> None:
    handle = getattr(entry, timer)
    if handle is not None:
        handle.cancel()
        setattr(entry, timer, None)


def _track_key(ps: interface.Playing) -> str:
    return "|".join((part or "").strip().lower() for part in (ps.artist, ps.album, ps.title))


def _is_playing(ps: interface.Playing) -> bool:
    # Music only: speakers also act as TV speakers (Apple TV audio routing);
    # shows/movies must not take over the display. Some are labelled Music but
    # have no artist and album at all (web audio sends empty strings instead).
    # Seeking = playing at a rate other than 1, which Automix does.
    return (
        ps.device_state in (DeviceState.Playing, DeviceState.Seeking)
        and ps.media_type == MediaType.Music
        and not (ps.artist is None and ps.album is None)
    )


def _is_gap(ps: interface.Playing) -> bool:
    """Says nothing definite: likely in between two tracks."""
    if ps.device_state in (DeviceState.Idle, DeviceState.Loading):
        return True
    return ps.device_state in (DeviceState.Playing, DeviceState.Seeking) and ps.title is None
