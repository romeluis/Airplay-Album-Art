"""AirPlay Album Art service entry point. Full design: ../../../design.md."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

import pyatv
from websockets.asyncio.server import serve

from .cache import ArtCache
from .config import Config, load_config
from .devices import device_ids, group_ids, is_speaker
from .monitor import Coordinator
from .pairing import pair_homeviews
from .server import Broadcaster

log = logging.getLogger(__name__)

_DISCOVERY_INTERVAL = 60
_DISCOVERY_SCAN_TIMEOUT = 5


async def _discovery_loop(coordinator: Coordinator) -> None:
    loop = asyncio.get_running_loop()
    while True:
        try:
            confs = await pyatv.scan(loop, timeout=_DISCOVERY_SCAN_TIMEOUT)
            for conf in confs:
                if is_speaker(conf):
                    coordinator.add_device(
                        device_ids(conf), conf.name, groups=group_ids(conf)
                    )
        except Exception as exc:
            log.warning("discovery scan failed: %s", exc)
        await asyncio.sleep(_DISCOVERY_INTERVAL)


async def _run(config: Config) -> None:
    broadcaster = Broadcaster()
    cache = None
    if config.cache_enabled:
        cache = ArtCache(Path(config.cache_dir).expanduser(), config.cache_max_mb * 1024 * 1024)
        log.info("art cache: %s (max %d MB)", cache.directory, config.cache_max_mb)
    coordinator = Coordinator(broadcaster, cache)

    for hp in config.homepods:
        coordinator.add_device({hp.identifier}, hp.name, hp.credentials)

    async with serve(broadcaster.handler, config.host, config.port):
        log.info("WebSocket server listening on ws://%s:%d/", config.host, config.port)
        tasks = [asyncio.create_task(broadcaster.keepalive_loop(), name="keepalive")]
        if config.auto:
            tasks.append(asyncio.create_task(_discovery_loop(coordinator), name="discovery"))
        await asyncio.gather(*tasks)


class _PortCheckFilter(logging.Filter):
    """Drops the traceback websockets logs when a client connects and closes
    without a request, as Home Server's periodic port check does."""

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        while exc is not None:
            if isinstance(exc, (EOFError, ConnectionError)):
                return False
            exc = exc.__cause__
        return True


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="airplay-art",
        description="Push HomePod/HomeView now-playing album art to an ESP32 display.",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("run", "pair"),
        default="run",
        help="run the service (default), or pair HomeViews by PIN",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="path to config file (default: %(default)s)",
    )
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    # pyatv is chatty at INFO for scan/connect internals
    logging.getLogger("pyatv").setLevel(logging.WARNING)

    logging.getLogger("websockets.server").addFilter(_PortCheckFilter())

    try:
        if args.command == "pair":
            asyncio.run(pair_homeviews())
        else:
            asyncio.run(_run(load_config(args.config)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
