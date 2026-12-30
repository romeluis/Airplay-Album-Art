"""One-time PIN pairing with HomeViews (`airplay-art pair`).

HomePods let anyone read what is playing; a HomeView wants a PIN shown on its
screen first. The resulting credentials are stored outside the repo and picked
up by the running service on its own.
"""

from __future__ import annotations

import asyncio
import os
from copy import copy

import pyatv
from pyatv import interface
from pyatv.const import Protocol
from pyatv.protocols.airplay.auth import hap
from pyatv.storage.file_storage import FileStorage

from .devices import CREDENTIALS_PATH, is_homeview

_CLIENT_NAME = "Album Art"
_SCAN_TIMEOUT = 5


def _announce_client_name() -> None:
    """OS 27 devices only display a PIN if the request says who is asking.

    pyatv 0.18.0 omits that header; drop this once a release contains
    https://github.com/postlund/pyatv/pull/2894.
    """
    procedure = hap.AirPlayHapPairSetupProcedure
    if getattr(procedure, "_announces_name", False):
        return
    original = procedure.__init__

    def patched(self, http, *args, **kwargs):
        original(self, _NamedConnection(http), *args, **kwargs)

    procedure.__init__ = patched
    procedure._announces_name = True


class _NamedConnection:
    """HttpConnection wrapper adding the client name to every POST."""

    def __init__(self, http) -> None:
        self._http = http

    async def post(self, uri, headers=None, **kwargs):
        headers = copy(headers) if headers else {}
        headers["X-Apple-Client-Name"] = _CLIENT_NAME
        return await self._http.post(uri, headers=headers, **kwargs)

    def __getattr__(self, name):
        return getattr(self._http, name)


async def pair_homeviews() -> None:
    _announce_client_name()
    loop = asyncio.get_running_loop()

    CREDENTIALS_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not CREDENTIALS_PATH.exists():
        CREDENTIALS_PATH.touch(mode=0o600)
        CREDENTIALS_PATH.write_text('{"version": 1, "devices": []}\n')
    os.chmod(CREDENTIALS_PATH, 0o600)
    storage = FileStorage(str(CREDENTIALS_PATH), loop)
    await storage.load()

    print("Looking for HomeViews...")
    homeviews = [c for c in await pyatv.scan(loop, timeout=_SCAN_TIMEOUT) if is_homeview(c)]
    if not homeviews:
        print("None found. Check that they are on and on this network.")
        return

    for conf in homeviews:
        if (await storage.get_settings(conf)).protocols.airplay.credentials:
            print(f"{conf.name}: already paired")
            continue
        answer = await asyncio.to_thread(input, f"{conf.name}: pair now? [Y/n] ")
        if answer.strip().lower() in ("", "y", "yes"):
            await _pair_one(conf, storage)


async def _pair_one(conf: interface.BaseConfig, storage: FileStorage) -> None:
    loop = asyncio.get_running_loop()
    handler = await pyatv.pair(conf, Protocol.AirPlay, loop, storage=storage, name=_CLIENT_NAME)
    try:
        await handler.begin()
        pin = await asyncio.to_thread(input, f"{conf.name}: PIN shown on its screen: ")
        handler.pin(int(pin.strip()))
        await handler.finish()
        if handler.has_paired:
            await storage.save()
            print(f"{conf.name}: paired")
    except Exception as exc:
        print(
            f"{conf.name}: pairing failed ({exc}). If no PIN appeared, set speaker "
            "access to Everyone in the Home app and try again."
        )
    finally:
        await handler.close()
