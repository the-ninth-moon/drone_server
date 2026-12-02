"""Hub-side authority, request lifecycle and snapshot (protocol v2.0).

The Hub is the only component allowed to originate control traffic (contract
§2).  Everything here is transport-free: it takes decoded agent messages and a
monotonic clock, and hands bytes to ``sendto``.

Rule numbers in comments refer to ``docs/protocol/v2/behavior.md``.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from . import contract
from .models import Address, DroneRecord, PendingRequest
from .registry import DroneRegistry

RETRANSMIT_INTERVAL_S = 0.075
RETRANSMIT_ATTEMPTS = 4
DISCRETE_RESULT_TIMEOUT_S = 8.0
TASK_STALE_AFTER_MS = 2000
STATE_FRESH_CEILING_MS = 1000
BATTERY_FRESH_CEILING_MS = 5000
HEARTBEAT_INTERVAL_S = 1.0

_CONTROL_ACTIONS = contract.ACTIONS


class ControlError(RuntimeError):
    """A refusal the operator interface can render; the message is the code."""


class HubControl:
    def __init__(self, sendto: Callable[[bytes, Address], None],
                 now: Callable[[], float] = time.monotonic) -> None:
        self.registry = DroneRegistry()
        self._sendto, self._now = sendto, now
        self.session_id = contract.new_session_id()
        self._sequence = 0

    # ------------------------------------------------------------------ wire

    def _next_sequence(self) -> int:
        self._sequence = self._sequence % contract.MAX_SEQUENCE + 1
        return self._sequence

    def _emit(self, record: DroneRecord, kind: str, data: dict[str, Any], *,
              pending_kind: str | None = None, action: str = "",
              operator_id: str | None = None,
              lease_id: str | None = None,
              params: dict[str, Any] | None = None) -> PendingRequest:
        now = self._now()
        message = contract.build(kind, record.drone_id, self.session_id,
                                 self._next_sequence(), int(time.time() * 1000), data)
        # The Hub validates its own traffic against the same contract module the
        # agent uses; a bug here can never escape onto the wire.
        try:
            contract.check_schema(message)
            contract.check_semantics(message)
            raw = contract.encode(message)
        except contract.ContractError as exc:
            raise ControlError("BAD_PARAMS: %s" % exc) from exc

        pending = PendingRequest(
            request_id=data.get("id", ""), drone_id=record.drone_id,
            kind=pending_kind or kind, action=action, operator_id=operator_id,
            wire=raw, created_at=now, last_sent_at=now, lease_id=lease_id,
            params=dict(params or {}),
        )
        record.pending[pending.request_id] = pending
        self._sendto(raw, record.address)
        return pending

    # --------------------------------------------------------------- inbound

    def receive_agent(self, message: dict[str, Any], address: Address) -> None:
        """Consume one contract-valid agent message from its actual source."""
        now, kind = self._now(), message["type"]

        if kind == "hello":
            prior = self.registry.get(message["drone_id"])
            stale = list(prior.pending.values()) if prior is not None else []
            record, restarted = self.registry.register_hello(message, address, now)
            if restarted:
                # B103: requests aimed at the old session must never be replayed.
                for pending in stale:
                    if pending.result is None:
                        pending.result = {"status": "unknown", "code": "RESULT_UNKNOWN",
                                          "message": "agent restarted"}
            return

        record = self.registry.get(message["drone_id"])
        if record is None:
            return
        if message["session_id"] != record.agent_session_id:
            return
        if address != record.address:
            return
        if kind == "bye":
            # B106: an explicit goodbye is offline immediately.
            record.last_seen_at = now - 1e6
            record.lease_id = None
            record.operator_id = None
            return

        record.last_seen_at = now
        data = message["data"]

        if kind == "window":
            record.latest_window_id = data["window_id"]
            record.latest_window_at = now
            record.window_valid_for_s = data["valid_for_ms"] / 1000.0
        elif kind == "state":
            record.state = data
            record.state_at = now
        elif kind == "event":
            record.events.append({**data, "received_at_ms": int(now * 1000)})
            if data["code"] == "AUTHORITY_LOST":
                # The agent expired or was revoked; mirror it so the UI stops
                # pretending this operator still flies (B303).
                record.lease_id = None
                record.operator_id = None
        elif kind == "error":
            record.last_error = {**data, "received_at_ms": int(now * 1000)}
        elif kind == "ack":
            pending = record.pending.get(data["id"])
            if pending is not None:
                pending.acknowledged = True
        elif kind == "result":
            pending = record.pending.get(data["id"])
            if pending is not None:
                pending.result = data
                pending.acknowledged = True
                record.results.append({
                    "id": data["id"], "action": pending.action,
                    "status": data["status"], "code": data["code"],
                    "message": data["message"], "at_ms": int(now * 1000),
                })
                if pending.kind == "authority" and pending.action == "grant" \
                        and data["status"] in ("success", "already_satisfied"):
                    record.lease_id = pending.lease_id
                elif data["code"] in ("LEASE_NOT_HELD", "LEASE_INVALID"):
                    # The agent says we do not hold it; believe the agent.
                    record.lease_id = None
                    record.operator_id = None

    # -------------------------------------------------------------- operator

    def grant(self, operator_id: str, drone_id: str) -> PendingRequest:
        record = self._record_for_control(drone_id)
        if record.operator_id not in (None, operator_id):
            raise ControlError("OPERATOR_BUSY")
        lease_id = contract.new_uuid()
        ttl_ms = int(record.timing.get("lease_ttl_ms", 3000))
        data = {
            "target_session_id": record.agent_session_id,
            "id": contract.new_request_id("a"),
            "op": "grant",
            "operator_id": operator_id,
            "lease_id": lease_id,
            "lease_ttl_ms": ttl_ms,
            "window_id": record.latest_window_id,
        }
        pending = self._emit(record, "authority", data, pending_kind="authority",
                             action="grant", operator_id=operator_id, lease_id=lease_id)
        record.operator_id = operator_id
        record.lease_ttl_s = ttl_ms / 1000.0
        return pending

    def revoke(self, operator_id: str, drone_id: str) -> PendingRequest | None:
        record = self._require_holder(drone_id, operator_id)
        lease_id = record.lease_id
        record.lease_id = None
        record.operator_id = None
        if lease_id is None:
            return None
        data = {
            "target_session_id": record.agent_session_id,
            "id": contract.new_request_id("a"),
            "op": "revoke",
            "lease_id": lease_id,
            "window_id": record.latest_window_id,
        }
        return self._emit(record, "authority", data, pending_kind="authority",
                          action="revoke", operator_id=operator_id)

    def command(self, operator_id: str, drone_id: str, action: str,
                params: dict[str, Any] | None = None,
                kind: str | None = None) -> PendingRequest:
        record = self._require_holder(drone_id, operator_id)
        if action not in record.capabilities:
            raise ControlError("UNSUPPORTED_ACTION")
        # v2.1: a declared vendor action is a normal command (B704).
        if action not in _CONTROL_ACTIONS and not contract.is_x_action(action):
            raise ControlError("UNSUPPORTED_ACTION")
        if not record.lease_id:
            raise ControlError("LEASE_NOT_HELD")
        params = dict(params or {})
        self._check_parameters(record, action, params)
        if action in _CONTROL_ACTIONS:
            # Core actions keep their contract-mandated lifecycle.
            resolved_kind = "task" if action == "goto" else "discrete"
        else:
            resolved_kind = kind or "discrete"
            if resolved_kind not in ("discrete", "task"):
                raise ControlError("BAD_PARAMS")
        data = {
            "target_session_id": record.agent_session_id,
            "id": contract.new_request_id("c"),
            "kind": resolved_kind,
            "action": action,
            "params": params,
            "window_id": record.latest_window_id,
            "lease_id": record.lease_id,
        }
        return self._emit(record, "command", data, pending_kind=resolved_kind,
                          action=action, operator_id=operator_id, params=params)

    def velocity(self, operator_id: str, drone_id: str, axes: dict[str, float]) -> None:
        record = self._require_holder(drone_id, operator_id)
        if not record.lease_id:
            raise ControlError("LEASE_NOT_HELD")
        self._require_window(record)
        data = {
            "target_session_id": record.agent_session_id,
            "window_id": record.latest_window_id,
            "lease_id": record.lease_id,
            "forward_m_s": float(axes.get("forward_m_s", 0.0)),
            "right_m_s": float(axes.get("right_m_s", 0.0)),
            "up_m_s": float(axes.get("up_m_s", 0.0)),
            "yaw_rate_deg_s": float(axes.get("yaw_rate_deg_s", 0.0)),
        }
        message = contract.build("velocity", record.drone_id, self.session_id,
                                 self._next_sequence(), int(time.time() * 1000), data)
        try:
            contract.check_schema(message)
            contract.check_semantics(message)
            raw = contract.encode(message)
        except contract.ContractError as exc:
            raise ControlError("BAD_PARAMS: %s" % exc) from exc
        self._sendto(raw, record.address)

    def operator_disconnected(self, operator_id: str) -> None:
        for record in self.registry.all():
            if record.operator_id == operator_id:
                try:
                    self.revoke(operator_id, record.drone_id)
                except ControlError:
                    record.operator_id = None
                    record.lease_id = None

    # ------------------------------------------------------------------ tick

    def heartbeat_tick(self) -> None:
        """One heartbeat per online vehicle per second (B302)."""
        now = self._now()
        for record in self.registry.all():
            if not self.registry.online(record, now) or record.conflicted:
                continue
            data = {
                "target_session_id": record.agent_session_id,
                # B207: this id may already be stale on arrival; it is only
                # evidence that the return path works.
                "window_id": record.latest_window_id,
                "lease_id": record.lease_id,
            }
            message = contract.build("heartbeat", record.drone_id, self.session_id,
                                     self._next_sequence(), int(time.time() * 1000), data)
            contract.check_schema(message)
            self._sendto(contract.encode(message), record.address)
            record.last_heartbeat_at = now

    def reliability_tick(self) -> None:
        """B404/B405: bounded retransmission, hard result deadline, fail closed."""
        now = self._now()
        for record in self.registry.all():
            if not self.registry.online(record, now):
                self._fail_closed(record)
                continue
            for pending in list(record.pending.values()):
                if pending.finished:
                    continue
                if pending.kind == "discrete" and \
                        now - pending.created_at >= self._discrete_timeout_s(
                            record, pending.action):
                    pending.result = {"status": "unknown", "code": "RESULT_UNKNOWN",
                                      "message": "agent result timeout"}
                    record.results.append({
                        "id": pending.request_id, "action": pending.action,
                        "status": "unknown", "code": "RESULT_UNKNOWN",
                        "message": "agent result timeout", "at_ms": int(now * 1000),
                    })
                    continue
                if pending.acknowledged or pending.attempts >= RETRANSMIT_ATTEMPTS:
                    continue
                if now - pending.last_sent_at >= RETRANSMIT_INTERVAL_S:
                    self._sendto(pending.wire, record.address)
                    pending.last_sent_at = now
                    pending.attempts += 1

    @staticmethod
    def _discrete_timeout_s(record: DroneRecord, action: str) -> float:
        """Result deadline for one action: the agent's declaration wins (B418)."""
        capability = record.capabilities.get(action)
        if isinstance(capability, dict):
            timeout_ms = capability.get("timeout_ms")
            if (isinstance(timeout_ms, int) and not isinstance(timeout_ms, bool)
                    and 1000 <= timeout_ms <= 120000):
                return timeout_ms / 1000.0
        return DISCRETE_RESULT_TIMEOUT_S

    def _fail_closed(self, record: DroneRecord) -> None:
        record.lease_id = None
        record.operator_id = None
        for pending in record.pending.values():
            if pending.result is None:
                pending.result = {"status": "unknown", "code": "RESULT_UNKNOWN",
                                  "message": "agent became offline"}

    # --------------------------------------------------------------- guards

    def _record_for_control(self, drone_id: str) -> DroneRecord:
        record = self.registry.get(drone_id)
        if record is None or not self.registry.online(record, self._now()):
            raise ControlError("DRONE_OFFLINE")
        if record.conflicted:
            raise ControlError("IDENTITY_CONFLICT")
        return record

    def _require_holder(self, drone_id: str, operator_id: str) -> DroneRecord:
        record = self._record_for_control(drone_id)
        if record.operator_id != operator_id:
            raise ControlError("NOT_CONTROLLER")
        self._require_window(record)
        return record

    def _require_window(self, record: DroneRecord) -> None:
        now = self._now()
        if record.latest_window_id is None or record.latest_window_at is None:
            raise ControlError("WINDOW_EXPIRED")
        if now - record.latest_window_at >= record.window_valid_for_s:
            raise ControlError("WINDOW_EXPIRED")

    @staticmethod
    def _check_parameters(record: DroneRecord, action: str, params: dict) -> None:
        capability = record.capabilities.get(action) or {}
        if action == "takeoff":
            span = capability.get("relative_altitude_m") or {}
            altitude = params.get("relative_altitude_m")
            if not isinstance(altitude, (int, float)) or isinstance(altitude, bool):
                raise ControlError("BAD_PARAMS")
            if "min" in span and not (span["min"] - 1e-9 <= altitude <= span["max"] + 1e-9):
                raise ControlError("OUT_OF_RANGE")
        elif action == "velocity":
            if params.get("op") not in ("start", "stop"):
                raise ControlError("BAD_PARAMS")
        elif action == "goto":
            position = params.get("position")
            if not isinstance(position, dict):
                raise ControlError("BAD_PARAMS")
            frames = capability.get("frames") or []
            if position.get("frame") not in frames:
                raise ControlError("OUT_OF_RANGE")
            # v2.1: reject an out-of-envelope target before it reaches the wire.
            span = capability.get("relative_altitude_m")
            if isinstance(span, dict):
                target = (position.get("up_m") if position.get("frame") == "enu"
                          else position.get("relative_altitude_m"))
                if isinstance(target, (int, float)) and not isinstance(target, bool):
                    if not (span["min"] - 1e-9 <= target <= span["max"] + 1e-9):
                        raise ControlError("OUT_OF_RANGE")

    # -------------------------------------------------------------- snapshot

    def snapshot(self) -> list[dict[str, Any]]:
        now = self._now()
        return [self._snapshot_one(record, now) for record in self.registry.all()]

    def _snapshot_one(self, record: DroneRecord, now: float) -> dict[str, Any]:
        state = record.state
        state_age_ms = None if record.state_at is None else int((now - record.state_at) * 1000)
        ages = {name: record.effective_age_ms(name, now)
                for name in ("facts", "pose", "battery", "gps", "home", "task", "link")}
        task = record.state_group("task")
        task_age = ages.get("task")
        task_target = None
        if task is not None:
            for pending in record.pending.values():
                if pending.kind == "task" and pending.result is None:
                    task_target = {"id": pending.request_id,
                                   "position": pending.params.get("position"),
                                   "speed_m_s": pending.params.get("speed_m_s")}
                    break
        return {
            "drone_id": record.drone_id,
            "agent_session_id": record.agent_session_id,
            "online": self.registry.online(record, now),
            "conflicted": record.conflicted,
            "vehicle": {
                "model": record.hello.get("vehicle", {}).get("model", "?"),
                "firmware": record.hello.get("vehicle", {}).get("firmware", "?"),
                "hostname": record.hello.get("hostname", "?"),
            },
            "capabilities": record.capabilities,
            "reports": record.hello.get("reports", []),
            "timing": record.timing,
            "operator_id": record.operator_id,
            "lease_active": record.lease_id is not None,
            "state": state,
            "state_age_ms": state_age_ms,
            "group_age_ms": ages,
            "stale": {
                "facts": not record.state_is_fresh(now, "facts", STATE_FRESH_CEILING_MS),
                "pose": not record.state_is_fresh(now, "pose", STATE_FRESH_CEILING_MS),
                "battery": not record.state_is_fresh(now, "battery", BATTERY_FRESH_CEILING_MS),
                "gps": not record.state_is_fresh(now, "gps", STATE_FRESH_CEILING_MS),
            },
            "task": task,
            "taskTarget": task_target,
            "task_stale": bool(task is not None and task_age is not None
                               and task_age > TASK_STALE_AFTER_MS),
            "events": list(record.events)[-15:],
            "results": list(record.results)[-10:],
            "last_error": record.last_error,
            "pending": [
                {"id": pending.request_id, "action": pending.action,
                 "kind": pending.kind, "acknowledged": pending.acknowledged,
                 "age_ms": int((now - pending.created_at) * 1000)}
                for pending in record.pending.values() if pending.result is None
            ],
        }
