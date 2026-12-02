"""Hub control logic: authority, request lifecycle, offline and staleness."""

from __future__ import annotations

import copy

import unittest

from hub import contract
from hub.control import ControlError, HubControl

DRONE = "sim-drone-01"
ADDRESS = ("127.0.0.1", 8090)
AGENT_SESSION = "0d6f8f0e-6a1f-4a3e-8f7e-2f6f0b9a1c33"

CAPABILITIES = {
    "arm": {}, "disarm": {},
    "takeoff": {"relative_altitude_m": {"min": 0.5, "max": 20.0}},
    "land": {},
    "velocity": {"max_forward_m_s": 3.0, "max_right_m_s": 3.0,
                 "max_up_m_s": 1.0, "max_yaw_rate_deg_s": 90.0},
    "goto": {"frames": ["wgs84", "enu"], "max_distance_m": 500.0,
             "max_speed_m_s": 5.0, "acceptance_radius_m": 1.0},
    "abort": {},
}


def hello_data(**overrides):
    data = {
        "role": "vehicle_agent",
        "vehicle": {"model": "SimUAV", "firmware": "sim-2.0.0"},
        "hostname": "sim-uav-01",
        "capabilities": CAPABILITIES,
        "reports": ["facts", "pose", "battery", "gps", "home", "task"],
        "events": True,
        "timing": {"window_ms": 300, "window_period_ms": 100, "lease_ttl_ms": 3000},
    }
    data.update(overrides)
    return data


def state_data(east=0.0, north=0.0, up=0.0, armed=True, in_air=True,
               active=False, ready=True, age_ms=0):
    return {
        "facts": {"age_ms": age_ms, "connected": True, "armed": armed,
                  "in_air": in_air, "landed": not in_air, "armable": not armed,
                  "failsafe": False, "mode": "OFFBOARD",
                  "relative_altitude_m": up,
                  "control": {"active": active, "ready": ready}},
        "pose": {"age_ms": age_ms, "heading_deg": 90.0,
                 "position_enu_m": {"east": east, "north": north, "up": up},
                 "velocity_enu_m_s": {"east": 0.0, "north": 0.0, "up": 0.0}},
    }


class Harness:
    def __init__(self):
        self.now = 1000.0
        self.sent = []
        self.control = HubControl(self._send, now=lambda: self.now)
        self.session = AGENT_SESSION
        self.sequence = 0

    def _send(self, raw, address):
        self.sent.append((contract.decode(raw), address))

    def feed(self, kind, data, session=None):
        self.sequence += 1
        message = contract.build(kind, DRONE, session or self.session,
                                 self.sequence, int(self.now * 1000), data)
        contract.check_schema(message)
        self.control.receive_agent(message, ADDRESS)
        return message

    def connect(self):
        self.feed("hello", hello_data())
        self.feed("window", {"window_id": contract.new_uuid(), "valid_for_ms": 300})
        self.feed("state", state_data())

    def acquire(self, operator="op-1"):
        pending = self.control.grant(operator, DRONE)
        self.feed("ack", {"id": pending.request_id})
        self.feed("result", {"id": pending.request_id, "status": "success",
                             "code": "ACCEPTED", "message": "granted"})
        return pending

    def last(self, kind=None):
        for message, _ in reversed(self.sent):
            if kind is None or message["type"] == kind:
                return message
        return None

    def sent_of(self, kind):
        return [message for message, _ in self.sent if message["type"] == kind]

    def snapshot(self):
        return self.control.snapshot()[0]

    def advance(self, seconds: float, keep_online: bool = True) -> None:
        """Advance the clock while the agent keeps reporting (1 Hz liveness)."""
        remaining = seconds
        while remaining > 0:
            step = min(1.0, remaining)
            self.now += step
            if keep_online:
                self.feed("window", {"window_id": contract.new_uuid(),
                                     "valid_for_ms": 300})
                self.feed("state", state_data())
                self.control.heartbeat_tick()
            self.control.reliability_tick()
            remaining -= step


class Registration(unittest.TestCase):
    def test_hello_registers_and_is_online(self):
        hub = Harness()
        hub.connect()
        snapshot = hub.snapshot()
        self.assertEqual(snapshot["drone_id"], DRONE)
        self.assertTrue(snapshot["online"])
        self.assertEqual(set(snapshot["capabilities"]), set(contract.ACTIONS))
        self.assertEqual(snapshot["vehicle"]["model"], "SimUAV")
        self.assertFalse(snapshot["lease_active"])

    def test_unknown_drone_messages_are_ignored(self):
        hub = Harness()
        hub.feed("state", state_data())
        self.assertEqual(hub.control.snapshot(), [])

    def test_foreign_session_is_ignored(self):
        hub = Harness()
        hub.connect()
        hub.feed("state", state_data(east=9.0), session=contract.new_uuid())
        self.assertEqual(hub.snapshot()["state"]["pose"]["position_enu_m"]["east"], 0.0)

    def test_session_restart_clears_lease_and_pending(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        self.assertTrue(hub.snapshot()["lease_active"])
        hub.control.command("op-1", DRONE, "arm")
        hub.session = contract.new_uuid()
        hub.feed("hello", hello_data())
        snapshot = hub.snapshot()
        self.assertFalse(snapshot["lease_active"])
        self.assertIsNone(snapshot["operator_id"])
        self.assertIsNone(snapshot["state"])


class Authority(unittest.TestCase):
    def test_grant_waits_for_the_agent_to_confirm_the_lease(self):
        hub = Harness()
        hub.connect()
        pending = hub.control.grant("op-1", DRONE)
        self.assertFalse(hub.snapshot()["lease_active"], "optimistic before the result")
        hub.feed("result", {"id": pending.request_id, "status": "success",
                            "code": "ACCEPTED", "message": "ok"})
        self.assertTrue(hub.snapshot()["lease_active"])

    def test_second_operator_is_busy(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        with self.assertRaises(ControlError) as caught:
            hub.control.grant("op-2", DRONE)
        self.assertEqual(str(caught.exception), "OPERATOR_BUSY")

    def test_release_revokes_and_clears(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        pending = hub.control.revoke("op-1", DRONE)
        self.assertEqual(pending.action, "revoke")
        self.assertFalse(hub.snapshot()["lease_active"])
        self.assertIsNone(hub.snapshot()["operator_id"])

    def test_authority_lost_event_clears_the_lease(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        hub.feed("event", {"id": "e-1", "code": "AUTHORITY_LOST",
                           "severity": "warning", "at_ms": int(hub.now * 1000)})
        snapshot = hub.snapshot()
        self.assertFalse(snapshot["lease_active"])
        self.assertIsNone(snapshot["operator_id"])

    def test_lease_rejection_clears_the_lease(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        request_id = hub.control.command("op-1", DRONE, "arm").request_id
        hub.feed("result", {"id": request_id, "status": "rejected",
                            "code": "LEASE_INVALID", "message": "stale"})
        self.assertFalse(hub.snapshot()["lease_active"])


class Requests(unittest.TestCase):
    def setUp(self):
        self.hub = Harness()
        self.hub.connect()
        self.hub.acquire()

    def test_command_carries_window_and_lease(self):
        pending = self.hub.control.command("op-1", DRONE, "arm")
        message = self.hub.last("command")
        lease_id = self.hub.control.registry.get(DRONE).lease_id
        self.assertEqual(message["data"]["id"], pending.request_id)
        self.assertEqual(message["data"]["kind"], "discrete")
        self.assertEqual(message["data"]["lease_id"], lease_id)
        self.assertIsNotNone(message["data"]["window_id"])
        self.assertEqual(message["data"]["target_session_id"], AGENT_SESSION)

    def test_goto_is_a_task_and_does_not_time_out(self):
        pending = self.hub.control.command("op-1", DRONE, "goto", {
            "position": {"frame": "enu", "east_m": 10.0, "north_m": 0.0, "up_m": 3.0}})
        self.assertEqual(pending.kind, "task")
        self.hub.advance(30.0)
        self.assertIsNone(pending.result, "a task has no 8 s deadline")

    def test_retransmission_is_bounded_to_four_sends(self):
        self.hub.control.command("op-1", DRONE, "arm")
        before = len(self.hub.sent_of("command"))
        for _ in range(40):
            self.hub.now += 0.05
            self.hub.control.reliability_tick()
        self.assertEqual(len(self.hub.sent_of("command")) - before, 3,
                         "first send plus three retransmissions")

    def test_discrete_result_timeout_becomes_unknown(self):
        pending = self.hub.control.command("op-1", DRONE, "arm")
        self.hub.advance(8.5)
        self.assertEqual(pending.result["code"], "RESULT_UNKNOWN")
        self.assertEqual(self.hub.snapshot()["results"][-1]["code"], "RESULT_UNKNOWN")

    def test_ack_stops_retransmission(self):
        pending = self.hub.control.command("op-1", DRONE, "arm")
        self.hub.feed("ack", {"id": pending.request_id})
        before = len(self.hub.sent_of("command"))
        for _ in range(40):
            self.hub.now += 0.05
            self.hub.control.reliability_tick()
        self.assertEqual(len(self.hub.sent_of("command")) - before, 0)

    def test_takeoff_altitude_is_checked_against_capabilities(self):
        with self.assertRaises(ControlError) as caught:
            self.hub.control.command("op-1", DRONE, "takeoff",
                                     {"relative_altitude_m": 50.0})
        self.assertEqual(str(caught.exception), "OUT_OF_RANGE")

    def test_unsupported_action_is_refused_locally(self):
        with self.assertRaises(ControlError) as caught:
            self.hub.control.command("op-1", DRONE, "reboot")
        self.assertEqual(str(caught.exception), "UNSUPPORTED_ACTION")

    def test_non_holder_cannot_command(self):
        with self.assertRaises(ControlError) as caught:
            self.hub.control.command("op-2", DRONE, "arm")
        self.assertEqual(str(caught.exception), "NOT_CONTROLLER")

    def test_expired_window_blocks_control(self):
        self.hub.now += 0.5  # no new window arrived
        with self.assertRaises(ControlError) as caught:
            self.hub.control.command("op-1", DRONE, "arm")
        self.assertEqual(str(caught.exception), "WINDOW_EXPIRED")

    def test_velocity_sample_is_fire_and_forget(self):
        self.hub.control.velocity("op-1", DRONE, {"forward_m_s": 0.5})
        message = self.hub.last("velocity")
        self.assertEqual(message["data"]["forward_m_s"], 0.5)
        self.assertNotIn("id", message["data"])


class Lifecycle(unittest.TestCase):
    def test_offline_fails_closed(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        hub.now += 4.0
        hub.control.reliability_tick()
        snapshot = hub.snapshot()
        self.assertFalse(snapshot["online"])
        self.assertFalse(snapshot["lease_active"])
        self.assertIsNone(snapshot["operator_id"])

    def test_bye_marks_offline_immediately(self):
        hub = Harness()
        hub.connect()
        hub.feed("bye", {"reason": "shutdown"})
        self.assertFalse(hub.snapshot()["online"])

    def test_heartbeat_carries_window_and_lease(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        hub.control.heartbeat_tick()
        heartbeat = hub.last("heartbeat")
        self.assertIsNotNone(heartbeat["data"]["window_id"])
        self.assertIsNotNone(heartbeat["data"]["lease_id"])
        self.assertEqual(heartbeat["data"]["target_session_id"], AGENT_SESSION)

    def test_heartbeat_without_lease_is_null(self):
        hub = Harness()
        hub.connect()
        hub.control.heartbeat_tick()
        self.assertIsNone(hub.last("heartbeat")["data"]["lease_id"])


class Staleness(unittest.TestCase):
    def test_transit_time_is_added_to_the_group_age(self):
        hub = Harness()
        hub.connect()
        hub.feed("state", state_data(age_ms=700))
        hub.now += 0.5
        snapshot = hub.snapshot()
        age = snapshot["group_age_ms"]["facts"]
        self.assertGreaterEqual(age, 1200)
        self.assertTrue(snapshot["stale"]["facts"])
        self.assertTrue(snapshot["stale"]["pose"])

    def test_fresh_state_is_not_stale(self):
        hub = Harness()
        hub.connect()
        snapshot = hub.snapshot()
        self.assertFalse(snapshot["stale"]["facts"])
        self.assertFalse(snapshot["stale"]["pose"])

    def test_task_block_and_target_are_exposed(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        pending = hub.control.command("op-1", DRONE, "goto", {
            "position": {"frame": "enu", "east_m": 12.0, "north_m": 4.0, "up_m": 3.0}})
        hub.feed("ack", {"id": pending.request_id})
        state = state_data()
        state["task"] = {"age_ms": 0, "id": pending.request_id, "action": "goto",
                         "phase": "executing", "percent": 40.0,
                         "started_at_ms": int(hub.now * 1000)}
        hub.feed("state", state)
        snapshot = hub.snapshot()
        self.assertEqual(snapshot["task"]["percent"], 40.0)
        self.assertEqual(snapshot["taskTarget"]["position"]["east_m"], 12.0)
        self.assertFalse(snapshot["task_stale"])

    def test_stale_task_is_flagged_but_not_failed(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        pending = hub.control.command("op-1", DRONE, "goto", {
            "position": {"frame": "enu", "east_m": 12.0, "north_m": 4.0, "up_m": 3.0}})
        hub.feed("ack", {"id": pending.request_id})
        state = state_data()
        state["task"] = {"age_ms": 2500, "id": pending.request_id, "action": "goto",
                         "phase": "executing", "percent": 40.0,
                         "started_at_ms": int(hub.now * 1000)}
        hub.feed("state", state)
        snapshot = hub.snapshot()
        self.assertTrue(snapshot["task_stale"])
        self.assertIsNone(pending.result)


# ---------------------------------------------------------------- v2.1 additions


def capabilities_with(**overrides):
    capabilities = copy.deepcopy(CAPABILITIES)
    for action, value in overrides.items():
        capabilities[action] = value
    return capabilities


class DeclaredTimeouts(unittest.TestCase):
    """B418: the agent's declared timeout_ms wins over the 8 s default."""

    def setUp(self):
        self.hub = Harness()
        capabilities = capabilities_with(takeoff={
            "relative_altitude_m": {"min": 0.5, "max": 20.0},
            "timeout_ms": 30000})
        self.hub.feed("hello", hello_data(capabilities=capabilities))
        self.hub.feed("window", {"window_id": contract.new_uuid(), "valid_for_ms": 300})
        self.hub.feed("state", state_data())
        self.hub.acquire()

    def test_hub_keeps_waiting_past_the_default(self):
        pending = self.hub.control.command("op-1", DRONE, "takeoff",
                                           {"relative_altitude_m": 2.0})
        self.hub.advance(10.0)
        self.assertIsNone(pending.result, "8 s default must not cut a 30 s action")

    def test_hub_gives_up_at_the_declared_timeout(self):
        pending = self.hub.control.command("op-1", DRONE, "takeoff",
                                           {"relative_altitude_m": 2.0})
        self.hub.advance(31.0)
        self.assertEqual(pending.result["code"], "RESULT_UNKNOWN")

    def test_out_of_bounds_vendor_timeout_falls_back_to_default(self):
        self.hub.feed("hello", hello_data(capabilities=capabilities_with(**{
            "x-fast": {"timeout_ms": 1},
            "x-huge": {"timeout_ms": 999999},
        })))
        self.hub.feed("window", {"window_id": contract.new_uuid(), "valid_for_ms": 300})
        self.hub.acquire()
        fast = self.hub.control.command("op-1", DRONE, "x-fast", {})
        self.hub.advance(1.0)
        self.assertIsNone(fast.result)
        self.hub.advance(7.5)
        self.assertEqual(fast.result["code"], "RESULT_UNKNOWN")

    def test_undeclared_action_still_uses_eight_seconds(self):
        pending = self.hub.control.command("op-1", DRONE, "arm")
        self.hub.advance(8.5)
        self.assertEqual(pending.result["code"], "RESULT_UNKNOWN")


class VendorCommands(unittest.TestCase):
    def setUp(self):
        self.hub = Harness()
        capabilities = capabilities_with(**{"x-gimbal": {"timeout_ms": 5000}})
        self.hub.feed("hello", hello_data(capabilities=capabilities))
        self.hub.feed("window", {"window_id": contract.new_uuid(), "valid_for_ms": 300})
        self.hub.feed("state", state_data())
        self.hub.acquire()

    def test_declared_vendor_action_is_sent_with_its_kind(self):
        pending = self.hub.control.command("op-1", DRONE, "x-gimbal",
                                           {"pitch_deg": -10.0}, kind="task")
        message = self.hub.last("command")
        self.assertEqual(message["data"]["action"], "x-gimbal")
        self.assertEqual(message["data"]["kind"], "task")
        self.assertEqual(pending.kind, "task")

    def test_vendor_action_defaults_to_discrete(self):
        self.hub.control.command("op-1", DRONE, "x-gimbal", {"pitch_deg": 0.0})
        self.assertEqual(self.hub.last("command")["data"]["kind"], "discrete")

    def test_undeclared_vendor_action_is_refused(self):
        with self.assertRaises(ControlError) as caught:
            self.hub.control.command("op-1", DRONE, "x-undeclared", {})
        self.assertEqual(str(caught.exception), "UNSUPPORTED_ACTION")

    def test_vendor_event_reaches_the_snapshot(self):
        self.hub.feed("event", {"id": "e-x1", "code": "x-GIMBAL_LOCKED",
                                "severity": "info", "at_ms": int(self.hub.now * 1000)})
        events = self.hub.snapshot()["events"]
        self.assertIn("x-GIMBAL_LOCKED", [event["code"] for event in events])

    def test_vendor_state_group_passes_through(self):
        state = state_data()
        state["x-gimbal"] = {"pitch_deg": -12.0}
        self.hub.feed("state", state)
        self.assertEqual(self.hub.snapshot()["state"]["x-gimbal"]["pitch_deg"], -12.0)


class GotoAltitudeEnvelope(unittest.TestCase):
    def setUp(self):
        self.hub = Harness()
        goto = {
            "frames": ["wgs84", "enu"], "max_distance_m": 500.0,
            "max_speed_m_s": 5.0, "acceptance_radius_m": 1.0,
            "relative_altitude_m": {"min": 1.0, "max": 50.0},
        }
        self.hub.feed("hello", hello_data(capabilities=capabilities_with(goto=goto)))
        self.hub.feed("window", {"window_id": contract.new_uuid(), "valid_for_ms": 300})
        self.hub.feed("state", state_data())
        self.hub.acquire()

    def test_altitude_above_envelope_is_refused_locally(self):
        with self.assertRaises(ControlError) as caught:
            self.hub.control.command("op-1", DRONE, "goto", {
                "position": {"frame": "enu", "east_m": 2.0, "north_m": 0.0,
                             "up_m": 60.0}})
        self.assertEqual(str(caught.exception), "OUT_OF_RANGE")

    def test_altitude_inside_envelope_is_sent(self):
        pending = self.hub.control.command("op-1", DRONE, "goto", {
            "position": {"frame": "enu", "east_m": 2.0, "north_m": 0.0, "up_m": 3.0}})
        self.assertEqual(pending.kind, "task")


class FlightPhasePassthrough(unittest.TestCase):
    def test_phase_is_exposed_in_the_snapshot(self):
        hub = Harness()
        hub.connect()
        state = state_data()
        state["facts"]["flight_phase"] = "taking_off"
        hub.feed("state", state)
        facts = hub.snapshot()["state"]["facts"]
        self.assertEqual(facts["flight_phase"], "taking_off")


class BackwardCompatibility(unittest.TestCase):
    """A v2.0 agent sends none of the v2.1 fields and must keep working."""

    def test_v2_0_hello_and_state_are_accepted(self):
        hub = Harness()
        hub.connect()
        snapshot = hub.snapshot()
        self.assertEqual(snapshot["capabilities"]["takeoff"],
                         {"relative_altitude_m": {"min": 0.5, "max": 20.0}})
        self.assertNotIn("flight_phase", snapshot["state"]["facts"])

    def test_v2_0_command_still_uses_the_eight_second_deadline(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        pending = hub.control.command("op-1", DRONE, "takeoff",
                                      {"relative_altitude_m": 2.0})
        hub.advance(8.5)
        self.assertEqual(pending.result["code"], "RESULT_UNKNOWN")

    def test_v2_0_agent_does_not_get_goto_altitude_guard(self):
        hub = Harness()
        hub.connect()
        hub.acquire()
        pending = hub.control.command("op-1", DRONE, "goto", {
            "position": {"frame": "enu", "east_m": 2.0, "north_m": 0.0,
                         "up_m": 900.0}})
        self.assertEqual(pending.kind, "task")


if __name__ == "__main__":
    unittest.main()
