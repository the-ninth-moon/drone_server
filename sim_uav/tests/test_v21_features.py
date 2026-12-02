"""v2.1 additions: per-action timeouts, goto altitude envelope, flight_phase, x-."""

from __future__ import annotations

import unittest

from sim_uav import contract
from sim_uav.agent import SimAgent
from sim_uav.config import from_dict
from tests.harness import Harness


def connect_and_arm(harness: Harness) -> None:
    harness.pump(0.2)
    harness.heartbeat()
    harness.grant()
    harness.command("arm")
    harness.wait_armed()


class Capabilities(unittest.TestCase):
    def test_v2_0_hello_carries_no_timeout(self):
        harness = Harness()
        capabilities = harness.messages[0]["data"]["capabilities"]
        for action in contract.ACTIONS:
            self.assertNotIn("timeout_ms", capabilities[action], action)

    def test_timeout_is_advertised_only_when_configured(self):
        harness = Harness(action_timeout_ms={"takeoff": 30000, "land": 30000})
        capabilities = harness.messages[0]["data"]["capabilities"]
        self.assertEqual(capabilities["takeoff"]["timeout_ms"], 30000)
        self.assertEqual(capabilities["land"]["timeout_ms"], 30000)
        self.assertNotIn("timeout_ms", capabilities["arm"])
        # and the resulting hello is still contract-legal
        contract.validate(contract.encode(harness.messages[0]))

    def test_goto_altitude_envelope_is_declared(self):
        harness = Harness()
        goto = harness.messages[0]["data"]["capabilities"]["goto"]
        self.assertEqual(goto["relative_altitude_m"], {"min": 0.5, "max": 120.0})

    def test_bad_timeout_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            from_dict({"action_timeout_ms": {"takeoff": 999}})
        with self.assertRaises(ValueError):
            from_dict({"action_timeout_ms": {"land": 120001}})
        with self.assertRaises(ValueError):
            from_dict({"action_timeout_ms": {"goto": 30000}})

    def test_action_timeout_helper_falls_back_to_eight_seconds(self):
        config = from_dict({})
        self.assertEqual(config.action_timeout_s("takeoff"), 8.0)
        tuned = from_dict({"action_timeout_ms": {"takeoff": 30000}})
        self.assertEqual(tuned.action_timeout_s("takeoff"), 30.0)
        self.assertEqual(tuned.action_timeout_s("land"), 8.0)


class DeclaredTimeout(unittest.TestCase):
    def test_pending_deadline_follows_the_declared_timeout(self):
        """B418: a 1.5 s takeoff budget must fail at 1.5 s, not at 8 s."""
        harness = Harness(action_timeout_ms={"takeoff": 1500})
        connect_and_arm(harness)
        started = harness.now
        request_id = harness.command("takeoff", {"relative_altitude_m": 20.0})
        self.assertTrue(harness.run_until(
            lambda: harness.result_for(request_id) is not None, 5.0))
        result = harness.result_for(request_id)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["code"], "EXECUTION_FAILED")
        self.assertLess(harness.now - started, 3.0)

    def test_default_timeout_still_uses_eight_seconds(self):
        harness = Harness()
        connect_and_arm(harness)
        started = harness.now
        request_id = harness.command("takeoff", {"relative_altitude_m": 20.0})
        harness.run_until(lambda: harness.result_for(request_id) is not None, 12.0)
        self.assertGreaterEqual(harness.now - started, 7.0)


class GotoEnvelope(unittest.TestCase):
    def setUp(self):
        self.harness = Harness()
        connect_and_arm(self.harness)
        self.harness.takeoff(2.5)

    def test_altitude_above_envelope_is_refused(self):
        request_id = self.harness.command("goto", {
            "position": {"frame": "enu", "east_m": 1.0, "north_m": 0.0, "up_m": 130.0}})
        self.harness.run_until(lambda: self.harness.result_for(request_id), 3.0)
        result = self.harness.result_for(request_id)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "OUT_OF_RANGE")

    def test_altitude_below_envelope_is_refused(self):
        request_id = self.harness.command("goto", {
            "position": {"frame": "enu", "east_m": 1.0, "north_m": 0.0, "up_m": 0.01}})
        self.harness.run_until(lambda: self.harness.result_for(request_id), 3.0)
        self.assertEqual(self.harness.result_for(request_id)["code"], "OUT_OF_RANGE")

    def test_altitude_inside_envelope_starts_a_task(self):
        request_id = self.harness.command("goto", {
            "position": {"frame": "enu", "east_m": 4.0, "north_m": 0.0, "up_m": 2.5}})
        self.harness.run_until(lambda: bool(self.harness.state.get("task")), 3.0)
        self.assertIsNone(self.harness.result_for(request_id))
        self.assertEqual(self.harness.state["task"]["action"], "goto")

    def test_wgs84_without_altitude_is_not_guarded(self):
        """No altitude given ⇒ no envelope to compare against."""
        home = self.harness.config.home
        request_id = self.harness.command("goto", {"position": {
            "frame": "wgs84", "latitude_deg": home.latitude_deg + 0.0001,
            "longitude_deg": home.longitude_deg}})
        self.harness.run_until(lambda: bool(self.harness.state.get("task")), 3.0)
        self.assertIsNone(self.harness.result_for(request_id))


class FlightPhase(unittest.TestCase):
    def test_phase_follows_the_mode(self):
        agent = SimAgent(from_dict({}))
        state = agent.state
        self.assertEqual(state._flight_phase(), "ground")
        agent.physics.mode = "AUTO_TAKEOFF"
        self.assertEqual(state._flight_phase(), "taking_off")
        agent.physics.mode = "AUTO_LAND"
        self.assertEqual(state._flight_phase(), "landing")
        agent.physics.mode = "HOLD"
        agent.physics.in_air = True
        agent.physics.landed = False
        self.assertEqual(state._flight_phase(), "airborne")

    def test_phase_observed_through_a_real_takeoff(self):
        harness = Harness()
        harness.pump(0.2)
        harness.heartbeat()
        harness.grant()
        harness.command("arm")
        harness.wait_armed()
        phases = set()
        request_id = harness.command("takeoff", {"relative_altitude_m": 3.0})
        while harness.result_for(request_id) is None:
            harness.pump(0.1)
            if harness.state:
                phases.add(harness.state["facts"]["flight_phase"])
        self.assertIn("taking_off", phases)
        self.assertIn("airborne", phases)

    def test_disconnected_phase_is_null(self):
        harness = Harness()
        data = harness.agent.state.build(harness.now, connected=False)
        self.assertIsNone(data["facts"]["flight_phase"])
        message = contract.build("state", harness.config.drone_id,
                                 contract.new_session_id(), 1, 1, data)
        contract.check_semantics(message)


class VendorNamespace(unittest.TestCase):
    def test_undeclared_vendor_action_is_a_normal_refusal(self):
        harness = Harness()
        connect_and_arm(harness)
        request_id = harness.command("x-probe-noop", {"reason": "test"})
        harness.run_until(lambda: harness.result_for(request_id), 3.0)
        result = harness.result_for(request_id)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "UNSUPPORTED_ACTION")
        # It must be a result, never a BAD_MESSAGE error.
        self.assertFalse([m for m in harness.messages if m["type"] == "error"])

    def test_vendor_state_group_would_pass_the_contract(self):
        harness = Harness()
        data = harness.agent.state.build(harness.now)
        data["x-gimbal"] = {"pitch_deg": -12.0}
        message = contract.build("state", harness.config.drone_id,
                                 contract.new_session_id(), 1, 1, data)
        contract.check_schema(message)


if __name__ == "__main__":
    unittest.main()
