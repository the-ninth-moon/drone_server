"""Hub-side ownership, upstream lease, and request correlation."""

from __future__ import annotations

import time
from typing import Any, Callable

from .models import Address, PendingRequest
from .protocol import ProtocolError, build_message, new_session_id
from .registry import DroneRegistry

WINDOW_VALID_FOR_S = 0.300


class ControlError(RuntimeError):
    pass


class HubControl:
    """The only component allowed to construct Hub → agent control messages."""

    def __init__(self, sendto: Callable[[bytes, Address], None], now: Callable[[], float] = time.monotonic) -> None:
        self.registry = DroneRegistry()
        self._sendto, self._now = sendto, now
        self.session_id = new_session_id()
        self._sequence = 0

    def _next_sequence(self) -> int:
        self._sequence += 1
        return self._sequence

    def receive_agent(self, message: dict[str, Any], address: Address) -> None:
        """Consume a schema-valid vehicle-agent message from its actual source."""
        now, kind = self._now(), message["type"]
        if kind == "hello":
            prior = self.registry.get(message["drone_id"])
            prior_pending = list(prior.pending.values()) if prior is not None else []
            record, restarted = self.registry.register_hello(message, address, now)
            if restarted:
                # Pending actions may have reached the old agent.  Do not replay.
                for pending in prior_pending:
                    pending.result = {"status": "unknown", "code": "RESULT_UNKNOWN", "message": "agent restarted"}
            return
        record = self.registry.get(message["drone_id"])
        if record is None or message["session_id"] != record.agent_session_id or address != record.address:
            return
        record.last_seen_at = now
        data = message["data"]
        if kind == "control_window":
            record.latest_window_id, record.latest_window_at = data["window_id"], now
        elif kind == "vehicle_state":
            record.vehicle_state = data
        elif kind == "telemetry":
            record.telemetry = data
        elif kind == "battery":
            record.battery = data
        elif kind == "command_ack" and data["request_session_id"] == self.session_id:
            pending = record.pending.get(data["request_sequence"])
            if pending:
                pending.acknowledged = True
        elif kind == "command_result" and data["request_session_id"] == self.session_id:
            pending = record.pending.get(data["request_sequence"])
            if pending:
                pending.result = data
                if pending.kind == "control_acquire" and data["status"] in {"accepted", "already_satisfied"}:
                    record.lease_id = data.get("lease_id")
                if pending.kind == "action:reboot" and data["status"] == "accepted":
                    record.controller_operator_id, record.lease_id = None, None
        elif kind == "heartbeat_response" and data["request_session_id"] == self.session_id:
            if not data["lease_active"]:
                record.lease_id = None

    def _record_for_control(self, drone_id: str) -> Any:
        record = self.registry.get(drone_id)
        if record is None or not self.registry.online(record, self._now()):
            raise ControlError("DRONE_OFFLINE")
        if record.conflicted:
            raise ControlError("IDENTITY_CONFLICT")
        if record.latest_window_id is None or record.latest_window_at is None or self._now() - record.latest_window_at >= WINDOW_VALID_FOR_S:
            raise ControlError("WINDOW_EXPIRED")
        return record

    def _send_discrete(
        self, record, kind: str, data: dict[str, Any], operator_id: str | None, *, pending_kind: str | None = None,
    ) -> PendingRequest:
        sequence = self._next_sequence()
        raw = build_message(kind, record.drone_id, self.session_id, sequence, data)
        now = self._now()
        pending = PendingRequest(record.drone_id, sequence, pending_kind or kind, operator_id, now, raw, now)
        record.pending[sequence] = pending
        self._sendto(raw, record.address)
        return pending

    def acquire(self, operator_id: str, drone_id: str) -> PendingRequest:
        record = self._record_for_control(drone_id)
        if record.controller_operator_id not in {None, operator_id}:
            raise ControlError("OPERATOR_BUSY")
        record.controller_operator_id = operator_id
        return self._send_discrete(record, "control_acquire", self._target(record), operator_id)

    def action(self, operator_id: str, drone_id: str, action: str, **parameters: Any) -> PendingRequest:
        record = self._record_for_control(drone_id)
        self._require_holder(record, operator_id)
        if action not in record.hello["capabilities"]:
            raise ControlError("UNSUPPORTED_ACTION")
        data = self._target(record, lease=True)
        data.update(action=action, **parameters)
        return self._send_discrete(record, "action", data, operator_id, pending_kind=f"action:{action}")

    def velocity(self, operator_id: str, drone_id: str, **axes: float) -> None:
        record = self._record_for_control(drone_id)
        self._require_holder(record, operator_id)
        data = self._target(record, lease=True)
        data.update(axes)
        raw = build_message("velocity_body", record.drone_id, self.session_id, self._next_sequence(), data)
        self._sendto(raw, record.address)

    def release(self, operator_id: str, drone_id: str) -> PendingRequest | None:
        record = self._record_for_control(drone_id)
        self._require_holder(record, operator_id)
        pending = self._send_discrete(record, "control_release", self._target(record, lease=True), operator_id) if record.lease_id else None
        record.controller_operator_id, record.lease_id = None, None
        return pending

    def operator_disconnected(self, operator_id: str) -> None:
        for record in self.registry.all():
            if record.controller_operator_id == operator_id:
                try:
                    self.release(operator_id, record.drone_id)
                except ControlError:
                    record.controller_operator_id, record.lease_id = None, None

    def heartbeat_tick(self) -> None:
        for record in self.registry.all():
            if not self.registry.online(record, self._now()) or record.conflicted:
                continue
            try:
                data = self._target(record)
            except ControlError:
                continue
            data["lease_id"] = record.lease_id if record.controller_operator_id else None
            raw = build_message("heartbeat", record.drone_id, self.session_id, self._next_sequence(), data)
            self._sendto(raw, record.address)

    def reliability_tick(self) -> None:
        """Perform bounded V1 retransmission and make offline state fail closed."""
        now = self._now()
        for record in self.registry.all():
            if not self.registry.online(record, now):
                record.controller_operator_id, record.lease_id = None, None
                for pending in record.pending.values():
                    if pending.result is None:
                        pending.result = {"status": "unknown", "code": "RESULT_UNKNOWN", "message": "agent became offline"}
                continue
            for pending in record.pending.values():
                if pending.result is not None:
                    continue
                age = now - pending.created_at
                if age >= 10.0:
                    pending.result = {"status": "unknown", "code": "RESULT_UNKNOWN", "message": "agent result timeout"}
                    continue
                interval = 1.0 if pending.acknowledged else 0.075
                if now - pending.last_sent_at >= interval and (pending.acknowledged or pending.attempts < 4):
                    self._sendto(pending.wire, record.address)
                    pending.last_sent_at, pending.attempts = now, pending.attempts + 1

    def snapshot(self) -> list[dict[str, Any]]:
        now = self._now()
        return [{
            "drone_id": record.drone_id, "agent_session_id": record.agent_session_id,
            "online": self.registry.online(record, now), "conflicted": record.conflicted,
            "controller_operator_id": record.controller_operator_id,
            "capabilities": list(record.hello["capabilities"]),
            # Expose readiness, never the lease secret itself.  A browser
            # must wait for this after acquire before sending actions.
            "control_lease_active": record.lease_id is not None,
            "vehicle_state": record.vehicle_state, "telemetry": record.telemetry, "battery": record.battery,
        } for record in self.registry.all()]

    @staticmethod
    def _target(record, lease: bool = False) -> dict[str, Any]:
        data = {"target_session_id": record.agent_session_id, "window_id": record.latest_window_id}
        if lease:
            if not record.lease_id:
                raise ControlError("LEASE_NOT_HELD")
            data["lease_id"] = record.lease_id
        return data

    @staticmethod
    def _require_holder(record, operator_id: str) -> None:
        if record.controller_operator_id != operator_id:
            raise ControlError("NOT_CONTROLLER")
