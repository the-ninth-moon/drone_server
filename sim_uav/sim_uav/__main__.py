"""Command line entry point: ``python -m sim_uav``."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import logging
import sys

from . import config as config_module
from .agent import SimAgent
from .config import Config
from .runtime import SimRuntime

LOGGER = logging.getLogger("sim_uav")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sim_uav",
        description="Simulated vehicle agent speaking UDP Control Protocol v2.1",
    )
    parser.add_argument("--config", help="JSON configuration file (see config.example.json)")
    parser.add_argument("--drone-id", help="vehicle identity shown in the Hub")
    parser.add_argument("--hub-host", help="control hub host or IP")
    parser.add_argument("--hub-port", type=int, help="control hub UDP port (default 8081)")
    parser.add_argument("--local-port", type=int,
                        help="local UDP port (default 8090, 0 for ephemeral)")
    parser.add_argument("--lat", type=float, help="home latitude in degrees")
    parser.add_argument("--lon", type=float, help="home longitude in degrees")
    parser.add_argument("--alt", type=float, help="home absolute altitude in metres")
    parser.add_argument("--loss", type=float,
                        help="drop this fraction of packets in both directions (0..1)")
    parser.add_argument("--latency-ms", type=float,
                        help="delay packets by this many milliseconds (+-25%%)")
    parser.add_argument("--seed", type=int, help="seed for deterministic impairment")
    parser.add_argument("--no-events", action="store_true", help="never emit the event stream")
    parser.add_argument("--log-level", default="INFO",
                        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
                        help="console log level")
    parser.add_argument("--quiet", action="store_true", help="disable the 1 Hz status line")
    return parser


def _load_config(args: argparse.Namespace) -> Config:
    config = config_module.load(args.config) if args.config else config_module.from_dict({})
    changes: dict = {}
    for name, value in (
        ("drone_id", args.drone_id),
        ("hub_host", args.hub_host),
        ("hub_port", args.hub_port),
        ("local_port", args.local_port),
    ):
        if value is not None:
            changes[name] = value
    if args.lat is not None or args.lon is not None or args.alt is not None:
        home = config.home
        changes["home"] = dataclasses.replace(
            home,
            latitude_deg=args.lat if args.lat is not None else home.latitude_deg,
            longitude_deg=args.lon if args.lon is not None else home.longitude_deg,
            altitude_m=args.alt if args.alt is not None else home.altitude_m,
        )
    impairment = {
        "loss": args.loss,
        "latency_ms": args.latency_ms,
        "seed": args.seed,
    }
    if any(value is not None for value in impairment.values()):
        changes["impairment"] = {key: value for key, value in impairment.items()
                                 if value is not None}
    if args.no_events:
        changes["events"] = False
    if args.quiet:
        changes["status_interval_s"] = 0.0
    return config_module.with_overrides(config, **changes)


async def _run(config: Config) -> None:
    agent = SimAgent(config)
    runtime = SimRuntime(agent, config)
    await runtime.run()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    try:
        config = _load_config(args)
    except (OSError, ValueError) as exc:
        print("invalid configuration: %s" % exc, file=sys.stderr)
        return 2
    LOGGER.info("simulated vehicle %s -> hub %s:%d (home %.5f,%.5f)",
                config.drone_id, config.hub_host, config.hub_port,
                config.home.latitude_deg, config.home.longitude_deg)
    if config.impairment["loss"] or config.impairment["latency_ms"]:
        LOGGER.info("impairment: loss=%.2f latency=%.0fms seed=%s",
                    config.impairment["loss"], config.impairment["latency_ms"],
                    config.impairment["seed"])
    try:
        asyncio.run(_run(config))
    except KeyboardInterrupt:
        LOGGER.info("stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
