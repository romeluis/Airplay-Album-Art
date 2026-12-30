"""Arbitration, mixing and artwork behaviour, driven by fake devices.

Event sequences mirror what real HomePods sent (service log, 2026-12-29).
"""

import asyncio
import io
from types import SimpleNamespace

import pytest
from PIL import Image
from pyatv.const import DeviceState, MediaType
from pyatv.interface import Playing

from airplay_art import monitor as m
from airplay_art import resolver
from airplay_art.art import NOTE_ART
from airplay_art.next_track import NextTrack

P, S, PAUSED, IDLE = (
    DeviceState.Playing, DeviceState.Seeking, DeviceState.Paused, DeviceState.Idle,
)


def jpeg(color):
    buf = io.BytesIO()
    Image.new("RGB", (80, 80), color).save(buf, "PNG")
    return buf.getvalue()


def ps(title, state=P, artist="Artist", album=None, media=MediaType.Music, pos=0, dur=200):
    return Playing(
        media_type=media, device_state=state, title=title, artist=artist,
        album=f"{title} album" if album is None else album, position=pos, total_time=dur,
    )


FILM = Playing(media_type=MediaType.Music, device_state=P, title="Spider-Man 3", total_time=8000)
NOTHING = Playing(media_type=MediaType.Unknown, device_state=IDLE)


class FakeBroadcaster:
    def __init__(self):
        self.log = []

    def set_state(self, **fields):
        self.log.append(("state", fields))

    def set_art(self, art):
        self.log.append(("art", art.art_id))

    @property
    def states(self):
        return [f for kind, f in self.log if kind == "state"]

    @property
    def arts(self):
        ids = [v for kind, v in self.log if kind == "art"]
        return [v for i, v in enumerate(ids) if i == 0 or ids[i - 1] != v]

    @property
    def last(self):
        return self.states[-1]


class Rig:
    def __init__(self):
        self.out = FakeBroadcaster()
        self.co = m.Coordinator(self.out)
        self.fetches = 0
        self.native = {}  # title -> bytes

    def device(self, name, ids=None, groups=None):
        self.co.add_device(ids or {name}, name, groups=groups)
        mon = self.co._devices[-1].monitor

        async def artwork(width, height):
            self.fetches += 1
            return SimpleNamespace(bytes=self.native.get(self.playing(mon)))

        mon.atv = SimpleNamespace(metadata=SimpleNamespace(artwork=artwork))
        return mon

    def playing(self, mon):
        entry = self.co._entry(mon)
        return entry.playing.title if entry.playing else None

    def send(self, mon, playstatus):
        self.co.on_playstatus(mon, playstatus)


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(m.DeviceMonitor, "start", lambda self: None)
    monkeypatch.setattr(m, "_MIX_CONFIRM", 0.01)
    monkeypatch.setattr(m, "_GAP_HOLD", 0.05)
    monkeypatch.setattr(m, "_SPINNER_DELAY", 0.05)
    monkeypatch.setattr(m, "_ART_RETRY_DELAYS", (0.05,))
    monkeypatch.setattr(resolver, "_LOOKUP_DELAY", 0.01)
    monkeypatch.setattr(resolver, "_ART_RETRY_DELAY", 0.02)

    async def nothing(*_):
        return None

    monkeypatch.setattr(resolver, "fetch_supplementary_artwork", nothing)
    monkeypatch.setattr(m, "fetch_next_track", nothing)
    return Rig()


async def test_mix_keeps_display_on_and_fades_to_new_cover(rig):
    rig.native = {"A": jpeg("red"), "B": jpeg("blue")}
    d = rig.device("pod")
    rig.send(d, ps("A", pos=150))
    await asyncio.sleep(0.03)
    rig.send(d, ps("A", S, pos=149))
    await asyncio.sleep(0.03)
    assert rig.out.last["mixing"]
    rig.send(d, ps("B", pos=52))
    await asyncio.sleep(0.03)

    assert all(s["playing"] for s in rig.out.states)
    assert len(rig.out.arts) == 2
    assert rig.out.last["mixing"] is False
    assert rig.out.last["fade_ms"] == m._FADE_AFTER_MIX_MS


async def test_mix_shows_next_cover_early_when_known(rig, monkeypatch):
    async def upcoming(_):
        return NextTrack(ps("B"), jpeg("blue"))

    monkeypatch.setattr(m, "fetch_next_track", upcoming)
    rig.native = {"A": jpeg("red"), "B": jpeg("blue")}
    d = rig.device("pod")
    rig.send(d, ps("A"))
    await asyncio.sleep(0.03)
    rig.send(d, ps("A", S))
    await asyncio.sleep(0.05)
    assert len(rig.out.arts) == 2
    # The fade length precedes the art frame it applies to.
    at = max(i for i, (kind, _) in enumerate(rig.out.log) if kind == "art")
    assert rig.out.log[at - 1][1]["fade_ms"] == m._FADE_MIX_MS

    rig.send(d, ps("B"))
    await asyncio.sleep(0.03)
    assert len(rig.out.arts) == 2  # already the right one


@pytest.mark.parametrize("after", [P, PAUSED])
async def test_abandoned_mix_restores_the_current_cover(rig, monkeypatch, after):
    async def upcoming(_):
        return NextTrack(ps("B"), jpeg("blue"))

    monkeypatch.setattr(m, "fetch_next_track", upcoming)
    rig.native = {"A": jpeg("red")}
    d = rig.device("pod")
    rig.send(d, ps("A"))
    await asyncio.sleep(0.03)
    rig.send(d, ps("A", S))
    await asyncio.sleep(0.05)
    rig.send(d, ps("A", after))
    assert len(rig.out.arts) == 3 and rig.out.arts[0] == rig.out.arts[2]


async def test_sped_up_playback_from_the_start_is_not_a_mix(rig):
    d = rig.device("pod")
    rig.send(d, ps("Podcast", S))
    await asyncio.sleep(0.03)
    assert rig.out.last["playing"] and not rig.out.last["mixing"]


async def test_stereo_pair_resolves_each_track_once(rig):
    rig.native = {"A": jpeg("red"), "B": jpeg("blue")}
    left = rig.device("left", groups={"tsid:1"})
    right = rig.device("right", groups={"tsid:1"})
    for title in "AB":
        rig.send(right, ps(title))
        rig.send(left, ps(title))
        rig.send(right, ps(title, pos=1))
        await asyncio.sleep(0.03)
    assert rig.fetches == 2
    assert rig.co._active.monitor is right

    rig.co.on_disconnect(right)  # the other half covers
    assert rig.co._active.monitor is left
    await asyncio.sleep(0.03)
    assert rig.fetches == 2 and all(s["playing"] for s in rig.out.states)


async def test_newer_source_in_another_room_takes_over(rig):
    a, b = rig.device("a", groups={"gid:1"}), rig.device("b", groups={"gid:2"})
    rig.send(a, ps("A"))
    rig.send(b, ps("B"))
    assert rig.co._active.monitor is b
    rig.send(b, ps("B", PAUSED))
    assert rig.co._active.monitor is a


async def test_both_identifier_spellings_are_one_device(rig):
    rig.co.add_device({"AA:BB:CC:DD:EE:FF"}, "pod")
    rig.co.add_device({"AABBCCDDEEFF"}, "pod")
    assert len(rig.co._devices) == 1


async def test_pause_is_immediate_but_a_gap_is_held(rig):
    d = rig.device("pod")
    rig.send(d, ps("A"))
    rig.send(d, NOTHING)
    assert rig.out.last["playing"]
    await asyncio.sleep(0.08)
    assert not rig.out.last["playing"]
    rig.send(d, ps("A"))
    rig.send(d, ps("A", PAUSED))
    assert not rig.out.last["playing"]


async def test_films_are_ignored_but_untagged_audio_is_not(rig):
    d = rig.device("pod")
    rig.send(d, FILM)
    assert not rig.out.last["playing"]
    rig.send(d, ps("chrome1", artist="", album=""))
    assert rig.out.last["playing"]


async def test_corrupt_artwork_ends_loading(rig):
    rig.native = {"A": b"not an image"}
    d = rig.device("pod")
    rig.send(d, ps("A"))
    await asyncio.sleep(0.3)
    assert rig.out.arts == [NOTE_ART.art_id]
    assert rig.out.last["art_pending"] is False


async def test_missing_artwork_is_retried(rig):
    d = rig.device("pod")
    rig.send(d, ps("A"))
    await asyncio.sleep(0.09)
    assert rig.out.arts == [NOTE_ART.art_id]
    rig.native = {"A": jpeg("red")}
    await asyncio.sleep(0.15)
    assert len(rig.out.arts) == 2


async def test_spinner_only_after_a_while(rig):
    rig.native = {"A": jpeg("red")}
    d = rig.device("pod")
    rig.send(d, ps("A"))
    await asyncio.sleep(0.03)
    rig.send(d, ps("B"))
    assert not rig.out.last["art_pending"]  # previous cover stays up
    await asyncio.sleep(0.06)
    assert rig.out.last["art_pending"]
