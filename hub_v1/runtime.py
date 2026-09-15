"""Async UDP lifecycle adapter for :class:`hub_v1.control.HubControl`."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from .control import HubControl
from .protocol import ProtocolError, parse_datagram


class _HubDatagramProtocol(asyncio.DatagramProtocol):
    def __init__(self, runtime: "HubRuntime") -> None:
        self.runtime = runtime

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.runtime._transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, address: tuple[str, int]) -> None:
        try:
            message = parse_datagram(data)
        except ProtocolError:
            return
        if message["type"] not in {"hello", "control_window", "heartbeat_response", "command_ack", "command_result", "vehicle_state", "telemetry", "battery", "error"}:
            return
        self.runtime.control.receive_agent(message, address)


class HubRuntime:
    def __init__(self, host: str = "0.0.0.0", port: int = 8081) -> None:
        self.host, self.port = host, port
        self._transport: asyncio.DatagramTransport | None = None
        self.control = HubControl(self._sendto)
        self._heartbeat_task: asyncio.Task | None = None
        self._reliability_task: asyncio.Task | None = None

    def _sendto(self, raw: bytes, address: tuple[str, int]) -> None:
        if self._transport is not None:
            self._transport.sendto(raw, address)

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: _HubDatagramProtocol(self), local_addr=(self.host, self.port))
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        self._reliability_task = asyncio.create_task(self._reliability_loop())

    async def stop(self) -> None:
        for task in (self._heartbeat_task, self._reliability_task):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        if self._transport:
            self._transport.close()
            self._transport = None

    async def _heartbeat_loop(self) -> None:
        while True:
            self.control.heartbeat_tick()
            await asyncio.sleep(1.0)

    async def _reliability_loop(self) -> None:
        while True:
            self.control.reliability_tick()
            await asyncio.sleep(0.025)
