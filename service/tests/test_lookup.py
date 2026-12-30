import aiohttp
from pyatv.interface import Playing

from airplay_art import lookup


class Response:
    def __init__(self, data):
        self.data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    def raise_for_status(self):
        pass

    async def json(self, content_type=None):
        return self.data

    async def read(self):
        return self.data


async def test_unreachable_itunes_still_reaches_deezer(monkeypatch):
    """November 2026: every placeholder shown for a real song had this cause."""

    def get(self, url, params=None):
        if "itunes" in url:
            raise aiohttp.ClientConnectionError("No route to host")
        if url == lookup._DEEZER_TRACK_URL:
            hit = {"title": "Take Five", "artist": {"name": "The Dave Brubeck Quartet"},
                   "album": {"cover_xl": "https://img/cover"}}
            return Response({"data": [hit]})
        return Response(b"image")

    monkeypatch.setattr(aiohttp.ClientSession, "get", get)
    ps = Playing(title="Take Five", artist="The Dave Brubeck Quartet",
                 album="Time Out", itunes_store_identifier=1)
    assert await lookup.fetch_supplementary_artwork(ps) == b"image"
