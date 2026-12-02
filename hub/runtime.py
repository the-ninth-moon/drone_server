"""Async UDP lifecycle adapter for :class:`hub.control.HubControl`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket

from . import contract
from .control import HEARTBEAT_INTERVAL_S, HubControl

RELIABILITY_INTERVAL_S = 0.025


def open_hub_socket(host: str, port: int) -> socket.socket:
    """Bind the Hub's UDP socket, immune to ICMP port-unreachable.

    Same Windows caveat as the agent side: an ICMP unreachable from a vanished
    vehicle must not wedge the receive loop.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    disable_reset = getattr(socket, "SIO_UDP_CONNRESET", None)
    if disable_reset is not None:
        try:
            sock.ioctl(disable_reset, False)
        except OSError:  # pragma: no cover - platform specific
            pass
    sock.bind((host, port))
    return sock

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

    def error_received(self, exc: Exception) -> None:
        self.runtime.on_udp_error(exc)


class HubRuntime:
    def __init__(self, host: str = "0.0.0.0", port: int = 8081) -> None:
        self.host, self.port = host, port
        self.bound_port: int | None = None
        self._transport: asyncio.DatagramTransport | None = None
        self.control = HubControl(self._sendto)
        self._tasks: list[asyncio.Task] = []
        self._recover_task: asyncio.Task | None = None

    def on_udp_error(self, exc: Exception) -> None:
        """Recover the endpoint instead of letting the receive loop die.

        A UDP socket that gets an ICMP port-unreachable (a vehicle that went
        away) can stop delivering to asyncio's Proactor loop on Windows while
        sends keep working; rebuilding the endpoint restores service.
        """
        logging.getLogger("hub.runtime").warning("udp error: %s", exc)
        if self._recover_task is None or self._recover_task.done():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:  # pragma: no cover - shutting down
                return
            self._recover_task = loop.create_task(self._recover_endpoint())

    async def _recover_endpoint(self) -> None:
        await asyncio.sleep(0.05)
        try:
            if self._transport is not None:
                self._transport.close()
                self._transport = None
            await asyncio.sleep(0)
            loop = asyncio.get_running_loop()
            sock = open_hub_socket(self.host, self.bound_port or self.port)
            await loop.create_datagram_endpoint(
                lambda: _HubDatagramProtocol(self), sock=sock)
        except OSError as exc:  # pragma: no cover - platform specific
            logging.getLogger("hub.runtime").error("udp endpoint rebuild failed: %s", exc)

    def _sendto(self, raw: bytes, address: tuple[str, int]) -> None:
        if self._transport is not None:
            self._transport.sendto(raw, address)

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        sock = open_hub_socket(self.host, self.port)
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _HubDatagramProtocol(self), sock=sock)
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
