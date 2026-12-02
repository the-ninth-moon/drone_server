"""Headless Hub: UDP only, no web server. Useful for protocol tests."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .runtime import HubRuntime

LOGGER = logging.getLogger("hub")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hub", description="UDP Control Protocol v2.1 hub (headless)")
    parser.add_argument("--host", default="0.0.0.0", help="bind address")
    parser.add_argument("--port", type=int, default=8081, help="UDP port (default 8081)")
    parser.add_argument("--log-level", default="INFO",
                        choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    async def run() -> None:
        runtime = HubRuntime(args.host, args.port)
        await runtime.start()
        LOGGER.info("headless hub listening on udp/%s:%d", args.host, args.port)
        try:
            while True:
                await asyncio.sleep(1.0)
        finally:
            await runtime.stop()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        LOGGER.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
