"""State group tests: presence, ages, nulls and contract legality (B501-B509)."""

import unittest

from sim_uav import contract
from sim_uav.agent import SimAgent
from sim_uav.config import from_dict


def message_for(config, data):
    return contract.build("state", config.drone_id, contract.new_session_id(),
                          1, 1_700_000_000_000, data)


class Groups(unittest.TestCase):
    def setUp(self):
        self.config = from_dict({"local_port": 0})
        self.agent = SimAgent(self.config)
        self.agent.start(1000.0)
        self.agent.tick(1000.04)
        self.agent.tick(1000.08)

    def test_facts_and_pose_are_always_present(self):
        data = self.agent.state.build(1000.1)
        self.assertIn("facts", data)
        self.assertIn("pose", data)
        contract.check_semantics(message_for(self.config, data))

    def test_gps_and_battery_carry_honest_ages(self):
        data = self.agent.state.build(1000.1)
        for group in ("gps", "battery"):
            self.assertIn(group, data)
            self.assertGreaterEqual(data[group]["age_ms"], 0)
            self.assertLessEqual(data[group]["age_ms"], contract.MAX_AGE_MS[group])

    def test_home_is_a_static_reference(self):
        data = self.agent.state.build(1000.1)
        self.assertIsNone(data["home"]["age_ms"])
        self.assertAlmostEqual(data["home"]["latitude_deg"],
                               self.config.home.latitude_deg, places=6)

    def test_pose_heading_is_inside_the_normalised_range(self):
        data = self.agent.state.build(1000.1)
        heading = data["pose"]["heading_deg"]
        self.assertGreaterEqual(heading, 0.0)
        self.assertLess(heading, 360.0)

    def test_disconnected_facts_are_all_null(self):
        data = self.agent.state.build(1000.1, connected=False)
        facts = data["facts"]
        self.assertFalse(facts["connected"])
        for key in contract.UNKNOWN_WHEN_DISCONNECTED:
            self.assertIsNone(facts[key], key)
        self.assertEqual(facts["control"], {"active": False, "ready": False})
        contract.check_semantics(message_for(self.config, data))

    def test_indoor_pose_allows_null_position(self):
        """B507: no localisation must not make the message illegal."""
        data = self.agent.state.build(1000.1)
        data["pose"]["position_enu_m"] = None
        data["pose"]["velocity_enu_m_s"] = None
        message_for(self.config, data)
        contract.check_semantics(message_for(self.config, data))
        contract.check_schema(message_for(self.config, data))

    def test_task_block_only_when_running(self):
        data = self.agent.state.build(1000.1)
        self.assertNotIn("task", data)
        block = {"age_ms": 0, "id": "c-1", "action": "goto", "phase": "executing",
                 "percent": 40.0, "started_at_ms": 1_700_000_000_000}
        data = self.agent.state.build(1000.1, task_block=block)
        self.assertEqual(data["task"]["percent"], 40.0)
        contract.check_schema(message_for(self.config, data))

    def test_stale_group_is_omitted_not_sent(self):
        self.agent.state._gps_at = 900.0  # pretend the fix is 100 s old
        data = self.agent.state.build(1000.1)
        self.assertNotIn("gps", data)


if __name__ == "__main__":
    unittest.main()
