"""Run the standalone V1 LAN Hub without legacy server dependencies."""

from __future__ import annotations

import argparse
import asyncio

from .runtime import HubRuntime


async def _main(host: str, port: int) -> None:
    runtime = HubRuntime(host, port)
    await runtime.start()
    print(f"UDP Control Protocol V1 Hub listening on {host}:{port}")
    try:
        await asyncio.Event().wait()
    finally:
        await runtime.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    try:
        asyncio.run(_main(args.host, args.port))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
