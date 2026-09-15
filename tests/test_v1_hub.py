from __future__ import annotations

import unittest

from hub_v1.control import ControlError, HubControl
from hub_v1.protocol import build_message, parse_datagram


DRONE = "px4-drone-01"
AGENT_A = "11111111-1111-4111-8111-111111111111"
AGENT_B = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
WINDOW = "33333333-3333-4333-8333-433333333333"
LEASE = "44444444-4444-4444-8444-444444444444"
ADDRESS = ("127.0.0.1", 43000)


class Clock:
    value = 0.0

    def __call__(self) -> float:
        return self.value


def message(kind: str, session: str, sequence: int, data: dict) -> dict:
    return parse_datagram(build_message(kind, DRONE, session, sequence, data))


def hello(session: str = AGENT_A) -> dict:
    return message("hello", session, 1, {
        "role": "vehicle_agent", "vehicle": "PX4", "hostname": "fake-agent",
        "capabilities": ["arm", "disarm", "takeoff", "land", "velocity_control_start", "velocity_control_stop", "velocity_body"],
        "limits": {
            "takeoff_relative_altitude_m": {"min": 0.5, "max": 20.0},
            "velocity_body": {"max_forward_m_s": 1.0, "max_right_m_s": 1.0, "max_up_m_s": 1.0, "max_yaw_rate_rad_s": 1.0, "timeout_ms": 300},
        },
    })


class HubControlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.hub = HubControl(lambda raw, address: self.sent.append((raw, address)), self.clock)
        self.hub.receive_agent(hello(), ADDRESS)
        self.hub.receive_agent(message("control_window", AGENT_A, 2, {"window_id": WINDOW, "valid_for_ms": 300}), ADDRESS)

    def _result(self, pending, status="accepted", code="ACCEPTED", **extra) -> None:
        data = {"request_session_id": self.hub.session_id, "request_sequence": pending.sequence,
                "status": status, "code": code, "message": "test result", **extra}
        self.hub.receive_agent(message("command_result", AGENT_A, 10 + pending.sequence, data), ADDRESS)

    def test_acquire_result_velocity_and_operator_release(self) -> None:
        acquire = self.hub.acquire("alice", DRONE)
        outbound = parse_datagram(self.sent[-1][0])
        self.assertEqual(outbound["type"], "control_acquire")
        self.assertEqual(outbound["data"]["target_session_id"], AGENT_A)
        self._result(acquire, lease_id=LEASE)

        action = self.hub.action("alice", DRONE, "arm")
        self.assertEqual(parse_datagram(self.sent[-1][0])["type"], "action")
        self._result(action)
        self.hub.velocity("alice", DRONE, forward_m_s=0.2, right_m_s=0.0, up_m_s=0.0, yaw_clockwise_rad_s=0.0)
        self.assertEqual(parse_datagram(self.sent[-1][0])["type"], "velocity_body")
        self.hub.operator_disconnected("alice")
        self.assertEqual(parse_datagram(self.sent[-1][0])["type"], "control_release")
        self.assertIsNone(self.hub.registry.get(DRONE).controller_operator_id)

    def test_reboot_requires_declared_capability_and_releases_control_on_accept(self) -> None:
        acquire = self.hub.acquire("alice", DRONE)
        self._result(acquire, lease_id=LEASE)
        with self.assertRaisesRegex(ControlError, "UNSUPPORTED_ACTION"):
            self.hub.action("alice", DRONE, "reboot")

        record = self.hub.registry.get(DRONE)
        record.hello["capabilities"].append("reboot")
        reboot = self.hub.action("alice", DRONE, "reboot")
        outbound = parse_datagram(self.sent[-1][0])
        self.assertEqual(outbound["type"], "action")
        self.assertEqual(outbound["data"]["action"], "reboot")
        self._result(reboot)
        self.assertIsNone(record.controller_operator_id)
        self.assertIsNone(record.lease_id)
        self.assertIn("reboot", self.hub.snapshot()[0]["capabilities"])

    def test_second_operator_cannot_take_an_active_controller(self) -> None:
        self.hub.acquire("alice", DRONE)
        with self.assertRaisesRegex(ControlError, "OPERATOR_BUSY"):
            self.hub.acquire("bob", DRONE)

    def test_agent_restart_marks_pending_unknown_and_requires_new_lease(self) -> None:
        pending = self.hub.acquire("alice", DRONE)
        self.clock.value = 0.1
        self.hub.receive_agent(hello(AGENT_B), ADDRESS)
        record = self.hub.registry.get(DRONE)
        self.assertEqual(pending.result["code"], "RESULT_UNKNOWN")
        self.assertEqual(record.agent_session_id, AGENT_B)
        self.assertIsNone(record.controller_operator_id)
        self.assertIsNone(record.lease_id)

    def test_simultaneous_same_drone_at_different_address_is_conflict(self) -> None:
        self.hub.receive_agent(hello(AGENT_B), ("127.0.0.2", 43001))
        record = self.hub.registry.get(DRONE)
        self.assertTrue(record.conflicted)
        with self.assertRaisesRegex(ControlError, "IDENTITY_CONFLICT"):
            self.hub.acquire("alice", DRONE)

    def test_expired_window_prevents_new_control(self) -> None:
        self.clock.value = 0.3
        with self.assertRaisesRegex(ControlError, "WINDOW_EXPIRED"):
            self.hub.acquire("alice", DRONE)

    def test_discrete_request_retries_the_identical_wire_and_times_out_unknown(self) -> None:
        pending = self.hub.acquire("alice", DRONE)
        first_wire = self.sent[-1][0]
        self.clock.value = 0.075
        self.hub.reliability_tick()
        self.assertEqual(self.sent[-1][0], first_wire)
        self.assertEqual(pending.attempts, 2)
        self.clock.value = 10.0
        self.hub.reliability_tick()
        self.assertEqual(pending.result["code"], "RESULT_UNKNOWN")

    def test_offline_agent_clears_hub_ownership_and_pending_request(self) -> None:
        pending = self.hub.acquire("alice", DRONE)
        self.clock.value = 3.001
        self.hub.reliability_tick()
        record = self.hub.registry.get(DRONE)
        self.assertIsNone(record.controller_operator_id)
        self.assertEqual(pending.result["code"], "RESULT_UNKNOWN")


if __name__ == "__main__":
    unittest.main()
