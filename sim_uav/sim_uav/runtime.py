"""UDP transport for the simulated agent, with deterministic impairment.

The runtime owns the socket and the clock; the agent owns the protocol. Impairment
(``--loss`` / ``--latency-ms``) is applied to **both** directions so the weak
network tests can reproduce B404 (retransmission) and B802 (stale velocity)
without touching the agent logic. With ``--seed`` the drop/delay decisions are
reproducible.
"""

from __future__ import annotations

import asyncio
import heapq
import logging
import random
import socket
import threading
import time

LOGGER = logging.getLogger("sim_uav.runtime")

TICK_INTERVAL_S = 0.02


def open_agent_socket(local_port: int) -> socket.socket:
    """Bind the agent's UDP socket, immune to ICMP port-unreachable.

    On Windows a UDP socket that ever receives ICMP port-unreachable (because
    the Hub was not listening yet) is put into the "connection reset" state by
    Winsock, and asyncio's overlapped receive loop stops delivering datagrams.
    The documented fix is to switch ``SIO_UDP_CONNRESET`` off; it is a no-op
    everywhere else.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    disable_reset = getattr(socket, "SIO_UDP_CONNRESET", None)
    if disable_reset is not None:
        try:
            sock.ioctl(disable_reset, False)
        except OSError:  # pragma: no cover - platform specific
            pass
    sock.bind(("0.0.0.0", local_port))
    return sock


class Impairment:
    def __init__(self, loss: float = 0.0, latency_ms: float = 0.0,
                 seed: int | None = None) -> None:
        self.loss = max(0.0, min(1.0, loss))
        self.latency_s = max(0.0, latency_ms) / 1000.0
        self._random = random.Random(seed)
        self.dropped = 0
        self.delayed = 0

    @property
    def active(self) -> bool:
        return self.loss > 0.0 or self.latency_s > 0.0

    def drop(self) -> bool:
        if self.loss <= 0.0:
            return False
        if self._random.random() < self.loss:
            self.dropped += 1
            return True
        return False

    def delay(self) -> float:
        if self.latency_s <= 0.0:
            return 0.0
        self.delayed += 1
        # +-25 % jitter keeps ordering mostly intact while still exercising
        # reordering tolerance (B801).
        return self.latency_s * (0.75 + 0.5 * self._random.random())


class SimRuntime(asyncio.DatagramProtocol):
    def __init__(self, agent, config) -> None:
        self.agent = agent
        self.config = config
        self.impairment = Impairment(
            loss=config.impairment["loss"],
            latency_ms=config.impairment["latency_ms"],
            seed=config.impairment["seed"],
        )
        self.transport: asyncio.DatagramTransport | None = None
        self.bound_port = 0
        self.bound_event = threading.Event()
        self._recover_task: asyncio.Task | None = None
        self._hub = (config.hub_addr, config.hub_port)
        self._outbound: list = []
        self._inbound: list = []
        self._timer = 0
        self._stopped = False
        self._last_status = 0.0

    # -- asyncio protocol ---------------------------------------------------

    def connection_made(self, transport) -> None:
        self.transport = transport
        self.bound_port = transport.get_extra_info("sockname")[1]
        self.bound_event.set()
        LOGGER.info("agent %s listening on udp/%d -> hub %s:%d",
                    self.config.drone_id, self.bound_port, *self._hub)

    def datagram_received(self, data: bytes, address) -> None:
        if self.impairment.drop():
            return
        delay = self.impairment.delay()
        if delay <= 0.0:
            self.agent.handle_datagram(data, address, time.monotonic())
            return
        self._timer += 1
        heapq.heappush(self._inbound,
                       (time.monotonic() + delay, self._timer, data, address))

    def error_received(self, exc: Exception) -> None:
        """A UDP error must never wedge the receive path.

        On Windows an ICMP port-unreachable (agent started before the Hub) makes
        asyncio's Proactor receive loop stop delivering while sends keep working.
        The socket itself recovers, so we simply rebuild the endpoint.
        """
        LOGGER.warning("udp error: %s", exc)
        if self._recover_task is None or self._recover_task.done():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:  # pragma: no cover - no loop during shutdown
                return
            self._recover_task = loop.create_task(self._recover_endpoint())

    async def _recover_endpoint(self) -> None:
        await asyncio.sleep(0.05)
        if self._stopped:
            return
        try:
            if self.transport is not None:
                self.transport.close()
                self.transport = None
            await asyncio.sleep(0)
            loop = asyncio.get_running_loop()
            sock = open_agent_socket(self.bound_port or self.config.local_port)
            await loop.create_datagram_endpoint(lambda: self, sock=sock)
            LOGGER.info("udp endpoint rebuilt on port %d", self.bound_port)
        except OSError as exc:  # pragma: no cover - platform specific
            LOGGER.error("udp endpoint rebuild failed: %s", exc)

    # -- main loop ----------------------------------------------------------

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        sock = open_agent_socket(self.config.local_port)
        await loop.create_datagram_endpoint(lambda: self, sock=sock)
        self.agent.start(time.monotonic())
        try:
            while not self._stopped:
                await asyncio.sleep(TICK_INTERVAL_S)
                self.step()
        finally:
            self.agent.shutdown(time.monotonic())
            self.flush_now()
            if self.transport is not None:
                self.transport.close()

    def stop(self) -> None:
        self._stopped = True

    def step(self) -> None:
        now = time.monotonic()
        self._deliver_due_inbound(now)
        self.agent.tick(now)
        for payload in self.agent.take_outbox():
            self._send(payload, now)
        self._flush_delayed(now)
        self._status(now)

    # -- plumbing -----------------------------------------------------------

    def _send(self, payload: bytes, now: float) -> None:
        if self.impairment.drop():
            return
        delay = self.impairment.delay()
        if delay <= 0.0:
            self._sendto(payload)
            return
        self._timer += 1
        heapq.heappush(self._outbound, (now + delay, self._timer, payload))

    def _sendto(self, payload: bytes) -> None:
        if self.transport is None:
            return
        try:
            self.transport.sendto(payload, self._hub)
        except OSError as exc:  # pragma: no cover - socket level
            LOGGER.warning("send failed: %s", exc)

    def _deliver_due_inbound(self, now: float) -> None:
        while self._inbound and self._inbound[0][0] <= now:
            _, _, data, address = heapq.heappop(self._inbound)
            self.agent.handle_datagram(data, address, now)

    def _flush_delayed(self, now: float) -> None:
        while self._outbound and self._outbound[0][0] <= now:
            _, _, payload = heapq.heappop(self._outbound)
            self._sendto(payload)

    def flush_now(self) -> None:
        while self._outbound:
            _, _, payload = heapq.heappop(self._outbound)
            self._sendto(payload)

    def _status(self, now: float) -> None:
        interval = self.config.status_interval_s
        if interval <= 0 or now - self._last_status < interval:
            return
        self._last_status = now
        LOGGER.info("%s", self.agent.status_line())
