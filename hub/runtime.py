"""Async UDP lifecycle adapter for :class:`hub.control.HubControl`."""

from __future__ import annotations

import asyncio
import contextlib

from . import contract
from .control import HEARTBEAT_INTERVAL_S, HubControl

RELIABILITY_INTERVAL_S = 0.025

# Only these directions are legal from a vehicle agent (contract §5).
AGENT_MESSAGE_TYPES = frozenset(
    {"hello", "bye", "window", "state", "event", "ack", "result", "error"}
)


class _HubDatagramProtocol(asyncio.DatagramProtocol):
    def __init__(self, runtime: "HubRuntime") -> None:
        self.runtime = runtime

    def connection_made(self, transport) -> None:
        self.runtime._transport = transport

    def datagram_received(self, data: bytes, address) -> None:
        try:
            message = contract.validate(data)
        except contract.ContractError:
            # B703: unknown or malformed traffic is dropped silently; the Hub
            # never answers an error with an error (B701).
            return
        if message["type"] not in AGENT_MESSAGE_TYPES:
            return
        self.runtime.control.receive_agent(message, address)


class HubRuntime:
    def __init__(self, host: str = "0.0.0.0", port: int = 8081) -> None:
        self.host, self.port = host, port
        self.bound_port: int | None = None
        self._transport: asyncio.DatagramTransport | None = None
        self.control = HubControl(self._sendto)
        self._tasks: list[asyncio.Task] = []

    def _sendto(self, raw: bytes, address: tuple[str, int]) -> None:
        if self._transport is not None:
            self._transport.sendto(raw, address)

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _HubDatagramProtocol(self), local_addr=(self.host, self.port))
        self.bound_port = transport.get_extra_info("sockname")[1]
        self._tasks = [
            asyncio.create_task(self._loop(self.control.heartbeat_tick,
                                           HEARTBEAT_INTERVAL_S)),
            asyncio.create_task(self._loop(self.control.reliability_tick,
                                           RELIABILITY_INTERVAL_S)),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks = []
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    async def _loop(self, step, interval: float) -> None:
        while True:
            step()
            await asyncio.sleep(interval)
