"""Which AirPlay devices we monitor, and how they are identified and grouped.

HomePods and HomeViews both report what they are playing over AirPlay. The
difference is authentication: a HomePod accepts anyone, a HomeView must be
paired once with an on-screen PIN (see pairing.py).
"""

from __future__ import annotations

from pathlib import Path

from pyatv import interface
from pyatv.const import Protocol

CREDENTIALS_PATH = Path("~/.config/airplay-art/pyatv.json").expanduser()

_HOMEPOD_MODEL = "AudioAccessory"
_HOMEVIEW_MODEL = "HomeAccessory"


def _model(conf: interface.BaseConfig) -> str:
    return str(getattr(conf.device_info, "raw_model", None) or "")


def is_homeview(conf: interface.BaseConfig) -> bool:
    return _model(conf).startswith(_HOMEVIEW_MODEL)


def is_speaker(conf: interface.BaseConfig) -> bool:
    return _model(conf).startswith((_HOMEPOD_MODEL, _HOMEVIEW_MODEL))


def normalize_id(identifier: str) -> str:
    """AirPlay advertises AA:BB:CC:DD:EE:FF, RAOP AABBCCDDEEFF. Same device."""
    return identifier.replace(":", "").replace("-", "").upper()


def device_ids(conf: interface.BaseConfig) -> set[str]:
    """Every AirPlay/RAOP identifier of the device, as pyatv spells them."""
    services = (conf.get_service(p) for p in (Protocol.AirPlay, Protocol.RAOP))
    return {s.identifier for s in services if s is not None and s.identifier}


def group_ids(conf: interface.BaseConfig) -> set[str] | None:
    """Groups the device belongs to right now; members play the same audio.

    tsid = stereo pair (permanent), gid = AirPlay group (changes whenever
    speakers are grouped or ungrouped). None = this scan did not say.
    """
    service = conf.get_service(Protocol.AirPlay)
    if service is None:
        return None
    return {
        f"{key}:{service.properties[key]}"
        for key in ("tsid", "gid")
        if service.properties.get(key)
    }
