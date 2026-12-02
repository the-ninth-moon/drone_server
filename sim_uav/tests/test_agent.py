"""Agent behaviour tests: the parts of behavior.md a unit test can pin down."""

import json
import unittest

from sim_uav import contract
from tests.harness import Harness


def errors_since(harness, index):
    return [message for message in harness.messages[index:] if message["type"] == "error"]


class Handshake(unittest.TestCase):
    def test_first_message_is_hello(self):
        harness = Harness()
        self.assertEqual(harness.messages[0]["type"], "hello")

    def test_hello_declares_the_seven_core_actions(self):
        harness = Harness()
        hello = harness.messages[0]["data"]
        self.assertEqual(set(hello["capabilities"]), set(contract.ACTIONS))
        self.assertTrue({"facts", "pose"} <= set(hello["reports"]))
        self.assertEqual(hello["timing"]["window_ms"], 300)
        contract.check_schema(harness.messages[0])

    def test_windows_are_issued_at_ten_hertz(self):
        harness = Harness()
        before = harness.types().count("window")
        harness.pump(1.0)
        self.assertGreaterEqual(harness.types().count("window") - before, 8)

    def test_state_does_not_exceed_ten_hertz(self):
        harness = Harness()
        before = harness.types().count("state")
        harness.pump(1.0)
        self.assertLessEqual(harness.types().count("state") - before, 11)

    def test_hello_stops_after_the_first_heartbeat(self):
        harness = Harness()
        harness.pump(1.2)
        count_after_handshake = harness.hello_sent
        harness.heartbeat()
        harness.pump(1.5)
        self.assertLessEqual(harness.hello_sent, count_after_handshake + 1)


class Requests(unittest.TestCase):
    def setUp(self):
        self.harness = Harness()
        self.harness.pump(0.2)
        self.harness.heartbeat()
        self.harness.grant()
        self.harness.pump(0.05)

    def test_accepted_request_gets_ack_and_result(self):
        request_id = self.harness.command("arm")
        self.harness.run_until(lambda: self.harness.result_for(request_id), 2.0)
        self.assertIn(request_id, self.harness.acks)
        self.assertEqual(self.harness.result_for(request_id)["status"], "success")

    def test_rejected_request_gets_no_ack(self):
        request_id = self.harness.command("takeoff", {"relative_altitude_m": 2.0})
        self.harness.run_until(lambda: self.harness.result_for(request_id), 2.0)
        result = self.harness.result_for(request_id)
        self.assertEqual(result["code"], "NOT_ARMED")
        self.assertNotIn(request_id, self.harness.acks)

    def test_no_lease_is_rejected(self):
        harness = Harness()
        harness.pump(0.2)
        harness.heartbeat()
        harness.pump(0.05)
        request_id = harness.command("arm", lease_id=contract.new_uuid())
        harness.run_until(lambda: harness.result_for(request_id), 2.0)
        self.assertEqual(harness.result_for(request_id)["code"], "LEASE_NOT_HELD")

    def test_stale_lease_id_is_rejected(self):
        request_id = self.harness.command("arm", lease_id=contract.new_uuid())
        self.harness.run_until(lambda: self.harness.result_for(request_id), 2.0)
        self.assertEqual(self.harness.result_for(request_id)["code"], "LEASE_INVALID")

    def test_expired_window_is_rejected(self):
        request_id = self.harness.command("arm", window_id=contract.new_uuid())
        self.harness.run_until(lambda: self.harness.result_for(request_id), 2.0)
        self.assertEqual(self.harness.result_for(request_id)["code"], "WINDOW_EXPIRED")

    def test_identical_retransmission_executes_once(self):
        self.harness.command("arm")
        self.harness.wait_armed()
        before = self.harness.event_codes().count("TAKEOFF_STARTED")
        request_id = contract.new_request_id("c")
        for _ in range(3):
            self.harness.command("takeoff", {"relative_altitude_m": 2.0},
                                 request_id=request_id)
        self.harness.run_until(lambda: self.harness.result_for(request_id), 20.0)
        started = self.harness.event_codes().count("TAKEOFF_STARTED") - before
        self.assertEqual(started, 1)
        self.assertEqual(self.harness.result_for(request_id)["status"], "success")

    def test_same_id_different_payload_conflicts(self):
        request_id = contract.new_request_id("c")
        self.harness.command("takeoff", {"relative_altitude_m": 2.0},
                             request_id=request_id)
        self.harness.command("takeoff", {"relative_altitude_m": 3.0},
                             request_id=request_id)
        self.harness.poll_until(lambda: any(
            data["code"] == "REQUEST_CONFLICT"
            for data in self.harness.results.values()), 3.0)
        self.assertTrue(any(data["code"] == "REQUEST_CONFLICT"
                            for data in self.harness.results.values()))

    def test_takeoff_above_capability_is_out_of_range(self):
        self.harness.command("arm")
        self.harness.wait_armed()
        request_id = self.harness.command("takeoff", {"relative_altitude_m": 50.0})
        self.harness.run_until(lambda: self.harness.result_for(request_id), 2.0)
        result = self.harness.result_for(request_id)
        self.assertEqual(result["code"], "OUT_OF_RANGE")

    def test_unknown_data_field_is_ignored(self):
        request_id = self.harness.command("arm", extra={"x-vendor": {"a": 1}})
        self.harness.run_until(lambda: self.harness.result_for(request_id), 2.0)
        self.assertEqual(self.harness.result_for(request_id)["status"], "success")


class Heartbeats(unittest.TestCase):
    def setUp(self):
        self.harness = Harness()
        self.harness.auto_heartbeat = False
        self.harness.pump(0.2)
        self.harness.heartbeat()
        self.harness.grant()

    def test_stale_window_in_heartbeat_still_renews(self):
        """B207: the window echoed by the hub is proof of the return path only."""
        self.harness.advance(2.0)
        self.harness.heartbeat(window_id=contract.new_uuid())
        self.harness.advance(2.0)
        self.assertTrue(self.harness.agent.lease.valid(self.harness.now))
        self.assertNotIn("AUTHORITY_LOST", self.harness.event_codes())

    def test_heartbeat_for_another_session_is_refused(self):
        index = len(self.harness.messages)
        self.harness.heartbeat(target_session=contract.new_uuid())
        codes = [message["data"]["code"] for message in errors_since(self.harness, index)]
        self.assertIn("SESSION_MISMATCH", codes)
        self.harness.advance(3.5)
        self.assertFalse(self.harness.agent.lease.valid(self.harness.now))

    def test_heartbeat_with_unknown_lease_does_not_renew(self):
        self.harness.heartbeat(lease_id=contract.new_uuid())
        self.harness.advance(3.5)
        self.assertFalse(self.harness.agent.lease.valid(self.harness.now))

    def test_expired_lease_hovers_and_reports(self):
        self.harness.heartbeat()
        self.harness.command("arm")
        self.harness.wait_armed()
        self.harness.advance(3.6)
        self.assertIn("AUTHORITY_LOST", self.harness.event_codes())
        facts = self.harness.state["facts"]
        self.assertFalse(facts["control"]["active"])
        self.assertFalse(self.harness.agent.physics.in_air and
                         self.harness.agent.physics.control_active)


class Velocity(unittest.TestCase):
    def setUp(self):
        self.harness = Harness()
        self.harness.pump(0.2)
        self.harness.heartbeat()
        self.harness.grant()
        self.harness.command("arm")
        self.harness.wait_armed()
        self.harness.command("takeoff", {"relative_altitude_m": 2.5})
        self.harness.run_until(lambda: self.harness.agent.physics.up > 2.4, 20.0)
        self.harness.wait_ready(15.0)
        self.harness.command("velocity", {"op": "start"})
        self.harness.pump(0.1)

    def test_over_limit_sample_is_refused_and_does_not_move(self):
        index = len(self.harness.messages)
        before = self.harness.agent.physics.north
        self.harness.velocity(forward=25.0)
        self.harness.pump(0.5)
        codes = [message["data"]["code"] for message in errors_since(self.harness, index)]
        self.assertIn("OUT_OF_RANGE", codes)
        self.assertAlmostEqual(self.harness.agent.physics.north, before, places=2)

    def test_closed_channel_drops_samples_silently(self):
        harness = Harness()
        harness.pump(0.2)
        harness.heartbeat()
        harness.grant()
        index = len(harness.messages)
        harness.velocity(forward=1.0)
        harness.pump(0.1)
        self.assertEqual(errors_since(harness, index), [])
        self.assertFalse(harness.agent.physics.control_active)

    def test_stale_samples_are_zeroed(self):
        """B802: silence longer than the window must stop the vehicle."""
        self.harness.velocity(forward=1.5)
        self.harness.pump(0.5)
        self.assertGreater(abs(self.harness.agent.physics.ve)
                           + abs(self.harness.agent.physics.vn), 0.3)
        self.harness.advance(1.5)
        speed = abs(self.harness.agent.physics.ve) + abs(self.harness.agent.physics.vn)
        self.assertLess(speed, 0.15)

    def test_samples_with_a_stale_window_are_dropped(self):
        self.harness.pump(0.4)
        self.harness.velocity(forward=2.0, window_id=contract.new_uuid())
        self.harness.pump(0.2)
        self.assertLess(abs(self.harness.agent.physics.ve), 0.2)


class Errors(unittest.TestCase):
    def test_error_message_is_never_answered(self):
        harness = Harness()
        harness.pump(0.2)
        before = len(harness.messages)
        harness.send("error", {"code": "BAD_MESSAGE", "message": "please do not loop"})
        harness.pump(0.1)
        self.assertEqual([m for m in harness.messages[before:] if m["type"] == "error"], [])

    def test_unsupported_version_is_reported_once(self):
        harness = Harness()
        harness.pump(0.2)
        raw = json.dumps({
            "version": 1, "type": "ack", "drone_id": "hub-01",
            "session_id": contract.new_uuid(), "sequence": 1, "timestamp_ms": 1,
            "data": {"id": "c-1"},
        }).encode("utf-8")
        index = len(harness.messages)
        harness.send_raw(raw)
        harness.send_raw(raw)
        codes = [message["data"]["code"] for message in errors_since(harness, index)]
        self.assertEqual(codes.count("UNSUPPORTED_VERSION"), 1)

    def test_wrong_direction_message_is_reported(self):
        harness = Harness()
        harness.pump(0.2)
        index = len(harness.messages)
        harness.send("window", {"window_id": contract.new_uuid(), "valid_for_ms": 300})
        codes = [message["data"]["code"] for message in errors_since(harness, index)]
        self.assertIn("UNSUPPORTED_MESSAGE", codes)

    def test_session_mismatch_on_command(self):
        harness = Harness()
        harness.pump(0.2)
        harness.heartbeat()
        harness.grant()
        index = len(harness.messages)
        harness.send("command", {
            "target_session_id": contract.new_uuid(), "id": "c-x", "kind": "discrete",
            "action": "arm", "params": {}, "window_id": harness.window,
            "lease_id": harness.lease,
        })
        codes = [message["data"]["code"] for message in errors_since(harness, index)]
        self.assertIn("SESSION_MISMATCH", codes)


if __name__ == "__main__":
    unittest.main()
