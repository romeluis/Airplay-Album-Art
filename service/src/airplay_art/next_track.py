"""Peek at the next item in a device's play queue (for the mix animation).

While Automix blends two tracks, now-playing keeps describing the outgoing one
until the blend is over. Asking for the following queue item reveals the
incoming track early. pyatv has no public API for this, so it reaches into the
MRP internals and treats any failure as "unknown".
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from pyatv import interface
from pyatv.const import MediaType, Protocol
from pyatv.protocols.mrp import messages, protobuf

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class NextTrack:
    playing: interface.Playing
    artwork: bytes | None


async def fetch_next_track(atv: interface.AppleTV) -> NextTrack | None:
    try:
        metadata = atv.metadata.get(Protocol.MRP)
        current = metadata.psm.playing
        request = messages.playback_queue_request(current.location + 1, 256, 256)
        protobuf.extract_inner(request).includeMetadata = True
        response = await metadata.protocol.send_and_receive(request)
        if not response.HasField("type"):
            return None
        items = protobuf.extract_inner(response).playbackQueue.contentItems
        # Some devices ignore the location and answer with the current item.
        item = next((i for i in items if i.identifier != current.item_identifier), None)
        if item is None or not item.metadata.title:
            return None
        meta = item.metadata
        return NextTrack(
            playing=interface.Playing(
                media_type=MediaType.Music,
                title=meta.title,
                artist=meta.trackArtistName or None,
                album=meta.albumName or None,
                itunes_store_identifier=meta.iTunesStoreIdentifier or None,
            ),
            artwork=item.artworkData or None,
        )
    except Exception as exc:
        log.debug("next track unavailable: %r", exc)
        return None
