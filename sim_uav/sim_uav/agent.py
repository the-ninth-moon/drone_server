"""Reference vehicle agent for UDP Control Protocol v2.1.

The agent is a pure message-driven state machine: the runtime hands it whole
datagrams and a monotonic clock, it hands back whole datagrams. That keeps it
testable without sockets and keeps the protocol logic independent of asyncio.

Everything temporal is here or in :mod:`authority`/:mod:`tasks`; the rules are
cited by their ``B`` number so a failing conformance scenario points straight at
the paragraph it violates.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from . import contract
from .authority import DedupCache, LeaseBook, WindowBook
from .physics import VehiclePhysics
from .state import StateBuilder
from .tasks import GotoTask

LOGGER = logging.getLogger("sim_uav.agent")

HEARTBEAT_SILENCE_BEFORE_REHELLO_S = 3.0
ERROR_REPEAT_INTERVAL_S = 5.0
RESERVED_ACTIONS = ("abort", "land")


@dataclass
class Pending:
    """A discrete command whose result waits for the airframe (B405/B406)."""

    key: tuple
    request_id: str
    kind: str
    deadline: float
    target_altitude_m: float = 0.0
    timeout_s: float = 0.0


class SimAgent:
    def __init__(self, config) -> None:
        self.config = config
        self.session_id = contract.new_session_id()
        self.sequence = 0
        self.physics = VehiclePhysics(
            limits=config.limits,
            home=config.home,
            battery_capacity_mah=config.battery_capacity_mah,
            battery_initial_percent=config.battery_initial_percent,
            failsafe=bool(config.failsafe),
        )
        self.windows = WindowBook(config.window_period_s, config.window_valid_s)
        self.lease = LeaseBook(config.timing["lease_ttl_ms"] / 1000.0)
        self.dedup = DedupCache()
        self.state = StateBuilder(
            self.physics,
            config.home,
            gps_hz=config.rates["gps_hz"],
            battery_hz=config.rates["battery_hz"],
            report_link=config.report_link,
            impairment=config.impairment,
        )
        self.task: GotoTask | None = None
        self.pending: dict[tuple, Pending] = {}

        self._outbox: list[bytes] = []
        self._task_key: tuple | None = None
        self._hello_confirmed = False
        self._last_heartbeat = -1e9
        self._next_hello = 0.0
        self._next_state = 0.0
        self._lease_lost_reported = False
        self._started_at = -1e9
        self._last_tick: float | None = None
        self._error_marks: dict[str, float] = {}
        self._log_marks: dict[str, float] = {}
        self._hub_window_seen: str | None = None
        self._event_counter = 0
        self._last_velocity_sample: float | None = None

    # ------------------------------------------------------------------ life

    def start(self, now: float) -> None:
        self._started_at = now
        self._next_hello = now
        self._emit_hello(now)

    def shutdown(self, now: float) -> None:
        self._emit("bye", {"reason": "shutdown"}, now)

    def take_outbox(self) -> list[bytes]:
        outbox, self._outbox = self._outbox, []
        return outbox

    def status_line(self) -> str:
        physics = self.physics
        return ("%s mode=%s armed=%s air=%s alt=%.2f lease=%s task=%s"
                % (self.config.drone_id, physics.mode, physics.armed,
                   physics.in_air, physics.up,
                   "held" if self.lease.valid(self._now()) else "none",
                   self.task.request_id if self.task else "-"))

    # --------------------------------------------------------------- inbound

    def handle_datagram(self, raw: bytes, peer: tuple, now: float) -> None:
        ok, layer, reason, message = contract.classify(raw)
        if not ok:
            self._on_invalid(raw, layer, reason, now)
            return
        if message["type"] == "error":
            # B701: never answer an error with an error.
            LOGGER.info("hub reported %s: %s", message["data"]["code"],
                        message["data"]["message"])
            return
        if not self._peer_allowed(peer):
            self._log_throttled("peer", now,
                                "ignoring datagram from %s:%s (not the configured hub)",
                                peer[0], peer[1])
            return

        kind = message["type"]
        if kind == "heartbeat":
            self._on_heartbeat(message, now)
        elif kind == "authority":
            self._handle_request(message, now, authority=True)
        elif kind == "command":
            self._handle_request(message, now, authority=False)
        elif kind == "velocity":
            self._on_velocity(message, now)
        else:
            self._send_error("UNSUPPORTED_MESSAGE",
                             "hub must not send %s" % kind, None, now)

    def _on_invalid(self, raw: bytes, layer: str, reason: str, now: float) -> None:
        if layer == "wire":
            # We cannot trust anything in the datagram, including its type.
            self._log_throttled("wire", now, "dropped undecodable datagram: %s", reason)
            return
        loose = _loose_json(raw)
        if isinstance(loose, dict) and loose.get("type") == "error":
            return
        if isinstance(loose, dict) and loose.get("version") not in (None, 2):
            self._send_error("UNSUPPORTED_VERSION",
                             "wire version %r is not accepted" % (loose.get("version"),),
                             None, now)
            return
        self._send_error("BAD_MESSAGE", reason, None, now)

    def _peer_allowed(self, peer: tuple) -> bool:
        host = self.config.hub_addr
        if host in ("", "0.0.0.0", "::"):
            return True
        return peer[0] == host

    def _on_heartbeat(self, message: dict, now: float) -> None:
        data = message["data"]
        if data["target_session_id"] != self.session_id:
            self._send_error("SESSION_MISMATCH",
                             "heartbeat is addressed to another session", None, now)
            return
        self._hello_confirmed = True
        self._last_heartbeat = now
        # B207: the window id in a heartbeat may already have rotated away; it is
        # only evidence that the return path works, never a lease condition.
        self._hub_window_seen = data["window_id"]
        lease_id = data["lease_id"]
        if lease_id is None:
            return
        if self.lease.lease_id is None or self.lease.lease_id != lease_id:
            self._log_throttled("lease-id", now,
                                "heartbeat carries unknown lease %s; not renewing", lease_id)
            return
        if not self.lease.renew(lease_id, now):
            self._log_throttled("lease-expired", now,
                                "heartbeat arrived after the lease expired; not renewing")

    def _on_velocity(self, message: dict, now: float) -> None:
        data = message["data"]
        if data["target_session_id"] != self.session_id:
            return
        if not self.windows.is_valid(data["window_id"], now):
            return  # B203: samples with a stale window are dropped silently
        if not self.lease.valid(now) or data["lease_id"] != self.lease.lease_id:
            return  # B509: no result channel for samples
        if not self.physics.control_active:
            self._log_throttled("control-inactive", now,
                                "velocity sample while the channel is closed")
            return
        limits = self.config.limits
        checks = (
            ("forward_m_s", limits.max_forward_m_s),
            ("right_m_s", limits.max_right_m_s),
            ("up_m_s", limits.max_up_m_s),
            ("yaw_rate_deg_s", limits.max_yaw_rate_deg_s),
        )
        for field, limit in checks:
            if abs(data[field]) > limit + 1e-9:
                self._send_error("OUT_OF_RANGE",
                                 "%s exceeds %.2f" % (field, limit), None, now)
                return  # B417: reject the whole sample, never clamp
        self.physics.set_body_velocity(
            data["forward_m_s"], data["right_m_s"], data["up_m_s"],
            data["yaw_rate_deg_s"])
        self._last_velocity_sample = now

    # -------------------------------------------------------------- requests

    def _handle_request(self, message: dict, now: float, *, authority: bool) -> None:
        data = message["data"]
        request_id = data["id"]
        if data["target_session_id"] != self.session_id:
            self._send_error("SESSION_MISMATCH",
                             "request is addressed to another session",
                             request_id, now)
            return

        key = (message["session_id"], request_id)
        fingerprint = self.dedup.fingerprint(data)
        entry = self.dedup.lookup(key, now)
        if entry is not None:
            if entry.fingerprint != fingerprint:
                self._emit_result(contract.result_data(
                    request_id, "rejected", "REQUEST_CONFLICT",
                    "same id, different payload"))
                return
            if entry.acked:
                self._emit("ack", {"id": request_id}, now)
            if entry.result is not None:
                self._emit("result", entry.result, now)
            return

        action = None if authority else data["action"]
        reserved = authority or action in RESERVED_ACTIONS or (
            action == "velocity" and data["params"].get("op") == "stop")
        self.dedup.remember(key, fingerprint, now, reserved=reserved)

        if not self.windows.is_valid(data["window_id"], now):
            self._reject(key, request_id, "WINDOW_EXPIRED", "receive window expired", now)
            return
        # ``authority`` is how a lease comes into existence, so it cannot
        # require one; only commands are gated on holding the lease.
        if not authority:
            if not self.lease.valid(now):
                self._reject(key, request_id, "LEASE_NOT_HELD", "no lease is held", now)
                return
            if data["lease_id"] != self.lease.lease_id:
                self._reject(key, request_id, "LEASE_INVALID", "stale lease id", now)
                return

        if authority:
            self._do_authority(data, key, now)
        else:
            self._do_command(data, key, now)

    def _do_authority(self, data: dict, key: tuple, now: float) -> None:
        op = data["op"]
        if op == "grant":
            self.lease.grant(data["lease_id"], data["operator_id"],
                             data["lease_ttl_ms"] / 1000.0, now)
            self._lease_lost_reported = False
            self._emit_event("AUTHORITY_GRANTED", now,
                             detail={"operator_id": data["operator_id"]})
            self._accept(key, data["id"], now)
            self._finish(key, data["id"], "success", "ACCEPTED",
                         "control granted to %s" % data["operator_id"], now)
            return

        if self.lease.lease_id is not None and data["lease_id"] != self.lease.lease_id:
            self._reject(key, data["id"], "LEASE_INVALID",
                         "revoke must name the lease that is actually held", now)
            return
        self._cancel_task(now, "TASK_PREEMPTED", "control revoked")
        self.physics.hover()
        self.lease.revoked()
        self._emit_event("AUTHORITY_LOST", now, severity="warning")
        self._accept(key, data["id"], now)
        self._finish(key, data["id"], "success", "ACCEPTED",
                     "control revoked; hovering", now)

    def _do_command(self, data: dict, key: tuple, now: float) -> None:
        action, params, request_id = data["action"], data["params"], data["id"]

        if action not in self.config.capabilities():
            self._reject(key, request_id, "UNSUPPORTED_ACTION",
                         "%s is not declared in hello.capabilities" % action, now)
            return

        outcome = self._precheck(action, params, now)
        if outcome is not None:
            status, code, message = outcome
            if status == "already_satisfied":
                self._accept(key, request_id, now)
                self._finish(key, request_id, status, code, message, now)
            else:
                self._reject(key, request_id, code, message, now)
            return

        if action == "abort":
            had_task = self.task is not None
            had_control = self.physics.control_active
            self._cancel_task(now, "TASK_PREEMPTED", "aborted by operator")
            self.physics.hover()
            self._accept(key, request_id, now)
            if had_task or had_control:
                self._finish(key, request_id, "success", "ACCEPTED",
                             "aborted; hovering", now)
            else:
                self._finish(key, request_id, "already_satisfied",
                             "ALREADY_SATISFIED", "nothing to abort", now)
            return

        if action == "arm":
            self.physics.arm()
            self._emit_event("ARMED", now)
            self._accept(key, request_id, now)
            self._finish(key, request_id, "success", "ACCEPTED", "armed", now)
            return

        if action == "disarm":
            self.physics.disarm()
            self._emit_event("DISARMED", now)
            self._accept(key, request_id, now)
            self._finish(key, request_id, "success", "ACCEPTED", "disarmed", now)
            return

        if action == "takeoff":
            self._cancel_task(now, "TASK_PREEMPTED", "preempted by takeoff")
            altitude = float(params["relative_altitude_m"])
            self.physics.takeoff(altitude)
            self._emit_event("TAKEOFF_STARTED", now, detail={"relative_altitude_m": altitude})
            self._accept(key, request_id, now)
            timeout_s = self.config.action_timeout_s(action)
            self.pending[key] = Pending(key=key, request_id=request_id, kind="takeoff",
                                        deadline=now + timeout_s,
                                        target_altitude_m=altitude, timeout_s=timeout_s)
            return

        if action == "land":
            self._cancel_task(now, "TASK_PREEMPTED", "preempted by land")
            self.physics.land()
            self._emit_event("LANDING_STARTED", now)
            self._accept(key, request_id, now)
            timeout_s = self.config.action_timeout_s(action)
            self.pending[key] = Pending(key=key, request_id=request_id, kind="land",
                                        deadline=now + timeout_s, timeout_s=timeout_s)
            return

        if action == "velocity":
            if params["op"] == "start":
                self._cancel_task(now, "TASK_PREEMPTED", "preempted by velocity control")
                self.physics.start_velocity_control()
                self._last_velocity_sample = now
                self._accept(key, request_id, now)
                self._finish(key, request_id, "success", "ACCEPTED",
                             "velocity channel open", now)
            else:
                self.physics.stop_velocity_control()
                self._accept(key, request_id, now)
                self._finish(key, request_id, "success", "ACCEPTED",
                             "velocity channel closed", now)
            return

        if action == "goto":
            self._cancel_task(now, "TASK_PREEMPTED", "preempted by goto")
            task = GotoTask(request_id, params, self.config.home, self.config.limits,
                            now, int(now * 1000), timeout_s=self.config.task_timeout_s)
            task.begin(self.physics)
            self.task = task
            self._task_key = key
            self._emit_event("TASK_STARTED", now, task_id=request_id,
                             detail={"frame": task.frame})
            self._accept(key, request_id, now)
            return

        self._reject(key, request_id, "UNSUPPORTED_ACTION", "unhandled action", now)

    def _precheck(self, action: str, params: dict, now: float):
        """Return ``(status, code, message)`` to short-circuit, or ``None``."""
        physics = self.physics
        if action == "arm":
            if physics.armed:
                return ("already_satisfied", "ALREADY_SATISFIED", "already armed")
            if physics.in_air:
                return ("rejected", "ALREADY_AIRBORNE", "cannot arm in flight")
            if not physics.armable:
                return ("rejected", "NOT_ARMABLE", "vehicle is not armable")
            return None
        if action == "disarm":
            if not physics.armed:
                return ("already_satisfied", "ALREADY_SATISFIED", "already disarmed")
            if physics.in_air:
                return ("rejected", "NOT_LANDED", "cannot disarm in flight")
            return None
        if action == "takeoff":
            if not physics.armed:
                return ("rejected", "NOT_ARMED", "arm before takeoff")
            if physics.in_air:
                return ("rejected", "ALREADY_AIRBORNE", "already airborne")
            if physics.mode == "AUTO_LAND":
                return ("rejected", "LANDING_IN_PROGRESS", "landing in progress")
            span = self.config.capabilities()["takeoff"]["relative_altitude_m"]
            altitude = float(params["relative_altitude_m"])
            if altitude < span["min"] - 1e-9 or altitude > span["max"] + 1e-9:
                return ("rejected", "OUT_OF_RANGE",
                        "altitude %.2f outside [%.2f, %.2f]"
                        % (altitude, span["min"], span["max"]))
            return None
        if action == "land":
            if not physics.in_air:
                return ("rejected", "NOT_AIRBORNE", "already on the ground")
            return None
        if action == "velocity":
            if params["op"] == "stop":
                if not physics.control_active:
                    return ("already_satisfied", "ALREADY_SATISFIED",
                            "velocity channel already closed")
                return None
            if physics.control_active:
                return ("already_satisfied", "ALREADY_SATISFIED",
                        "velocity channel already open")
            if not physics.armed:
                return ("rejected", "NOT_ARMED", "arm before velocity control")
            if not physics.in_air:
                return ("rejected", "NOT_AIRBORNE", "take off before velocity control")
            if physics.failsafe:
                return ("rejected", "CONTROL_NOT_READY", "failsafe is engaged")
            if not physics.readiness(now):
                return ("rejected", "CONTROL_NOT_READY", "vehicle is not stable yet")
            return None
        if action == "goto":
            if not physics.armed:
                return ("rejected", "NOT_ARMED", "arm before goto")
            if not physics.in_air:
                return ("rejected", "NOT_AIRBORNE", "take off before goto")
            capability = self.config.capabilities().get("goto")
            frame = params["position"]["frame"]
            if capability is None or frame not in capability["frames"]:
                return ("rejected", "OUT_OF_RANGE", "frame %r is not supported" % frame)
            probe = GotoTask("probe", params, self.config.home, self.config.limits,
                             now, int(now * 1000))
            distance = physics.horizontal_distance_to(probe.goal_east, probe.goal_north)
            if distance > capability["max_distance_m"]:
                return ("rejected", "OUT_OF_RANGE",
                        "target is %.0f m away, limit is %.0f m"
                        % (distance, capability["max_distance_m"]))
            # v2.1: the altitude envelope is enforced here as well as in the Hub,
            # because a target can be reached by a peer that skipped the check.
            span = capability.get("relative_altitude_m")
            position = params["position"]
            target_altitude = (position.get("up_m") if frame == "enu"
                               else position.get("relative_altitude_m"))
            if span is not None and target_altitude is not None:
                if not (span["min"] - 1e-9 <= target_altitude <= span["max"] + 1e-9):
                    return ("rejected", "OUT_OF_RANGE",
                            "target altitude %.2f m outside [%.2f, %.2f]"
                            % (target_altitude, span["min"], span["max"]))
            if self.state._gps is None or self.state._gps["fix_type"] < 2:
                return ("rejected", "STATE_UNAVAILABLE", "no usable position fix")
            return None
        return None

    # --------------------------------------------------------------- replies

    def _accept(self, key: tuple, request_id: str, now: float) -> None:
        entry = self.dedup.lookup(key, now)
        if entry is not None and not entry.acked:
            entry.acked = True
        self._emit("ack", {"id": request_id}, now)

    def _finish(self, key: tuple, request_id: str, status: str, code: str,
                message: str, now: float) -> None:
        data = contract.result_data(request_id, status, code, message)
        self.dedup.complete(key, data, now)
        self._emit("result", data, now)

    def _reject(self, key: tuple, request_id: str, code: str,
                message: str, now: float) -> None:
        # B407: a rejected request gets no ack, only the result.
        data = contract.result_data(request_id, "rejected", code, message)
        self.dedup.complete(key, data, now)
        self._emit("result", data, now)

    def _emit_result(self, data: dict) -> None:
        self._emit("result", data, self._now())

    def _send_error(self, code: str, message: str, request_id: str | None,
                    now: float) -> None:
        mark = self._error_marks.get(code, -1e9)
        if now - mark < ERROR_REPEAT_INTERVAL_S:
            return
        self._error_marks[code] = now
        self._emit("error", contract.error_data(code, message, request_id), now)

    def _emit_event(self, code: str, now: float, severity: str = "info",
                    task_id: str | None = None, detail: dict | None = None) -> None:
        if not self.config.events:
            return
        self._event_counter += 1
        data = {
            "id": "e-%04d" % self._event_counter,
            "code": code,
            "severity": severity,
            "at_ms": int(now * 1000),
        }
        if task_id is not None:
            data["task_id"] = task_id
        if detail is not None:
            data["detail"] = detail
        self._emit("event", data, now)

    # ----------------------------------------------------------------- tasks

    def _cancel_task(self, now: float, code: str, message: str) -> None:
        if self.task is None:
            return
        task, key = self.task, self._task_key
        task.cancel(self.physics)
        self._emit_event("TASK_CANCELLED", now, task_id=task.request_id)
        if key is not None:
            self._finish(key, task.request_id, "cancelled", code, message, now)
        self.task = None
        self._task_key = None

    def _update_task(self, now: float) -> None:
        if self.task is None:
            return
        outcome = self.task.update(self.physics, now)
        if outcome == "arrived":
            task, key = self.task, self._task_key
            self._emit_event("TASK_ARRIVED", now, task_id=task.request_id)
            if key is not None:
                self._finish(key, task.request_id, "success", "ACCEPTED",
                             "arrived inside the acceptance radius", now)
            self.task = None
            self._task_key = None
        elif outcome == "timeout":
            task, key = self.task, self._task_key
            self._emit_event("TASK_FAILED", now, severity="warning",
                             task_id=task.request_id,
                             detail={"code": "TASK_TIMEOUT"})
            if key is not None:
                self._finish(key, task.request_id, "failed", "TASK_TIMEOUT",
                             "task exceeded its time limit", now)
            self.task = None
            self._task_key = None

    def _update_pending(self, now: float) -> None:
        for key, pending in list(self.pending.items()):
            if pending.kind == "takeoff":
                reached = (self.physics.mode == "HOLD"
                           and abs(self.physics.up - pending.target_altitude_m) < 0.05)
                if reached:
                    self._emit_event("TAKEOFF_COMPLETED", now,
                                     detail={"relative_altitude_m": round(self.physics.up, 2)})
                    self._finish(key, pending.request_id, "success", "ACCEPTED",
                                 "reached %.2f m" % self.physics.up, now)
                    self.pending.pop(key, None)
                    continue
            elif pending.kind == "land":
                if self.physics.landed and not self.physics.in_air:
                    self._emit_event("LANDING_COMPLETED", now)
                    self._finish(key, pending.request_id, "success", "ACCEPTED",
                                 "landed", now)
                    self.pending.pop(key, None)
                    continue
            if now > pending.deadline:
                # The agent could decide ("it did not finish"), so `failed` is
                # more useful than `unknown`; B406 only forbids silence.
                self._finish(key, pending.request_id, "failed", "EXECUTION_FAILED",
                             "%s did not finish within %.0f ms"
                             % (pending.kind, pending.timeout_s * 1000),
                             now)
                self.pending.pop(key, None)

    # ------------------------------------------------------------------ tick

    def tick(self, now: float) -> None:
        dt = 0.0 if self._last_tick is None else max(0.0, now - self._last_tick)
        self._last_tick = now

        self.physics.tick(dt, now)
        self.state.sample(now)
        self._watch_lease(now)
        self._watch_velocity(now)
        self._update_task(now)
        self._update_pending(now)
        self._emit_due(now)

    def _watch_velocity(self, now: float) -> None:
        """B802: a sample is only valid inside its window; silence means hover."""
        if not self.physics.control_active or self._last_velocity_sample is None:
            return
        if now - self._last_velocity_sample <= self.windows.valid_s:
            return
        self._last_velocity_sample = None
        self.physics.zero_velocity()
        self._log_throttled("velocity-stale", now,
                            "no velocity sample for %.0f ms; zeroing",
                            self.windows.valid_s * 1000)

    def _watch_lease(self, now: float) -> None:
        if self.lease.lease is None or not self.lease.expired(now):
            return
        if self._lease_lost_reported:
            return
        self._lease_lost_reported = True
        LOGGER.warning("control lease expired; zeroing velocity and hovering")
        self._cancel_task(now, "TASK_PREEMPTED", "lease expired")
        self.physics.hover()
        self._emit_event("AUTHORITY_LOST", now, severity="warning")

    def _emit_due(self, now: float) -> None:
        if not self._hello_confirmed or now - self._last_heartbeat > HEARTBEAT_SILENCE_BEFORE_REHELLO_S:
            self._hello_confirmed = False
            if now >= self._next_hello:
                self._emit_hello(now)
        if self.windows.due(now):
            self._emit("window", self.windows.issue(now), now)
        if now >= self._next_state:
            task_block = self.task.state_block(now) if self.task is not None else None
            self._emit("state", self.state.build(now, task_block=task_block), now)
            self._next_state = now + 1.0 / self.config.rates["state_hz"]

    # ------------------------------------------------------------------ wire

    def _emit_hello(self, now: float) -> None:
        self._next_hello = now + 1.0 / self.config.rates["hello_hz"]
        self._emit("hello", self.config.hello_data(), now)

    def _emit(self, kind: str, data: dict, now: float) -> None:
        self.sequence = self.sequence % contract.MAX_SEQUENCE + 1
        message = contract.build(kind, self.config.drone_id, self.session_id,
                                 self.sequence, int(now * 1000), data)
        contract.check_schema(message)
        contract.check_semantics(message)
        self._outbox.append(contract.encode(message))

    def _now(self) -> float:
        return self._last_tick if self._last_tick is not None else self._started_at

    def _log_throttled(self, key: str, now: float, message: str, *args) -> None:
        if now - self._log_marks.get(key, -1e9) < 5.0:
            return
        self._log_marks[key] = now
        LOGGER.info(message, *args)


def _loose_json(raw: bytes):
    import json
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None
