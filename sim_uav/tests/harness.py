"""In-process harness: drives the agent with a virtual clock, no sockets.

Conformance goes over real UDP (black box); this harness is for unit tests where
we want to assert on the agent's own outbox without timing noise.
"""

from __future__ import annotations

import json

from sim_uav import contract
from sim_uav.agent import SimAgent
from sim_uav.config import from_dict

START = 1000.0


class Harness:
    def __init__(self, **overrides):
        raw = {"local_port": 0}
        raw.update(overrides)
        self.config = from_dict(raw)
        self.agent = SimAgent(self.config)
        self.now = START
        self.peer = (self.config.hub_addr, self.config.hub_port)
        self.hub_session = contract.new_session_id()
        self.sequence = 0
        self.window = None
        self.lease: str | None = None
        self.messages: list = []
        self.state: dict | None = None
        self.results: dict = {}
        self.acks: dict = {}
        self.events: list = []
        self.hello_sent = 0
        self.auto_heartbeat = True
        self._next_heartbeat = START + 0.2
        self.agent.start(self.now)
        self.pump()

    # -- clock -------------------------------------------------------------

    def pump(self, seconds: float = 0.02, step: float = 0.02) -> None:
        remaining = seconds
        while remaining > 1e-9:
            delta = min(step, remaining)
            self.now += delta
            if self.auto_heartbeat and self.now >= self._next_heartbeat:
                self._next_heartbeat = self.now + 1.0
                self.heartbeat()
            self.agent.tick(self.now)
            self._collect()
            remaining -= delta

    def advance(self, seconds: float) -> None:
        self.pump(seconds)

    def run_until(self, predicate, timeout: float = 10.0, step: float = 0.02) -> bool:
        deadline = self.now + timeout
        while self.now < deadline:
            self.pump(step, step)
            if predicate():
                return True
        return False

    # -- outbound collection ----------------------------------------------

    def _collect(self) -> None:
        for raw in self.agent.take_outbox():
            message = contract.decode(raw)
            self.messages.append(message)
            kind, data = message["type"], message["data"]
            if kind == "window":
                self.window = data["window_id"]
            elif kind == "state":
                self.state = data
            elif kind == "hello":
                self.hello_sent += 1
            elif kind == "ack":
                self.acks[data["id"]] = data
            elif kind == "result":
                self.results[data["id"]] = data
            elif kind == "event":
                self.events.append(data)

    def drain(self) -> list:
        self._collect()
        return self.messages

    def types(self) -> list:
        return [message["type"] for message in self.messages]

    def event_codes(self) -> list:
        return [event["code"] for event in self.events]

    def result_for(self, request_id: str) -> dict | None:
        return self.results.get(request_id)

    # -- inbound -----------------------------------------------------------

    def send_raw(self, raw: bytes, peer: tuple | None = None) -> None:
        self.agent.handle_datagram(raw, peer or self.peer, self.now)
        self._collect()

    def send(self, kind: str, data: dict) -> dict:
        self.sequence += 1
        message = contract.build(kind, "hub-01", self.hub_session, self.sequence,
                                 int(self.now * 1000), data)
        self.send_raw(contract.encode(message))
        return message

    def heartbeat(self, lease_id: str | None = None, window_id: str | None = None,
                  target_session: str | None = None) -> None:
        self.send("heartbeat", {
            "target_session_id": target_session or self.agent.session_id,
            "window_id": self.window if window_id is None else window_id,
            "lease_id": self.lease if lease_id is None else lease_id,
        })

    def grant(self, operator_id: str = "web-alice", lease_id: str | None = None,
              ttl_ms: int = 3000, request_id: str = "a-1") -> str:
        lease = lease_id or contract.new_uuid()
        self.send("authority", {
            "target_session_id": self.agent.session_id,
            "id": request_id,
            "op": "grant",
            "operator_id": operator_id,
            "lease_id": lease,
            "lease_ttl_ms": ttl_ms,
            "window_id": self.window,
        })
        self.lease = lease
        return lease

    def revoke(self, request_id: str = "a-2") -> None:
        self.send("authority", {
            "target_session_id": self.agent.session_id,
            "id": request_id,
            "op": "revoke",
            "lease_id": self.lease,
            "window_id": self.window,
        })

    def command(self, action: str, params: dict | None = None,
                kind: str | None = None, request_id: str | None = None,
                window_id: str | None = None, lease_id: str | None = None,
                extra: dict | None = None) -> str:
        request_id = request_id or contract.new_request_id("c")
        data = {
            "target_session_id": self.agent.session_id,
            "id": request_id,
            "kind": kind or ("task" if action == "goto" else "discrete"),
            "action": action,
            "params": params if params is not None else {},
            "window_id": window_id or self.window,
            "lease_id": lease_id or self.lease,
        }
        if extra:
            data.update(extra)
        self.send("command", data)
        return request_id

    def velocity(self, forward: float = 0.0, right: float = 0.0, up: float = 0.0,
                 yaw_rate: float = 0.0, window_id: str | None = None,
                 lease_id: str | None = None) -> None:
        self.send("velocity", {
            "target_session_id": self.agent.session_id,
            "window_id": window_id or self.window,
            "lease_id": lease_id or self.lease,
            "forward_m_s": forward,
            "right_m_s": right,
            "up_m_s": up,
            "yaw_rate_deg_s": yaw_rate,
        })

    # -- convenience sequences --------------------------------------------

    def connect(self) -> None:
        """hello -> heartbeat -> grant, the way a Hub does it."""
        self.pump(0.12)
        self.heartbeat()
        self.pump(0.12)
        self.grant()

    def takeoff(self, altitude: float = 3.0, timeout: float = 12.0) -> dict:
        request_id = self.command("takeoff", {"relative_altitude_m": altitude})
        assert self.run_until(lambda: self.result_for(request_id) is not None, timeout)
        return self.result_for(request_id)

    def wait_ready(self, timeout: float = 10.0) -> bool:
        return self.run_until(
            lambda: bool(self.state and self.state["facts"]["control"]["ready"]), timeout)

    def wait_armed(self, timeout: float = 5.0) -> bool:
        return self.run_until(lambda: self.agent.physics.armed, timeout)

    def poll_until(self, predicate, timeout: float = 5.0) -> bool:
        return self.run_until(predicate, timeout)
