"""Task machine tests: goto convergence, progress rules, cancel and timeout."""

import unittest

from sim_uav import contract
from sim_uav.physics import Home, ModelLimits, VehiclePhysics, geo_to_enu
from sim_uav.tasks import GotoTask

HOME = Home(latitude_deg=32.04, longitude_deg=118.78, altitude_m=12.0)


def airborne(altitude=2.5):
    physics = VehiclePhysics(limits=ModelLimits(), home=HOME)
    physics.arm()
    physics.takeoff(altitude)
    now = 0.0
    for _ in range(int(6.0 / 0.02)):
        now += 0.02
        physics.tick(0.02, now)
    return physics, now


class Resolution(unittest.TestCase):
    def test_enu_target_is_taken_verbatim(self):
        task = GotoTask("c-1", {"position": {"frame": "enu", "east_m": 10.0,
                                             "north_m": -4.0, "up_m": 3.0}},
                        HOME, ModelLimits(), 0.0, 0)
        self.assertEqual((task.goal_east, task.goal_north, task.goal_up), (10.0, -4.0, 3.0))

    def test_wgs84_target_is_projected_onto_home(self):
        target_lat = HOME.latitude_deg + 20.0 / 111_320.0
        task = GotoTask("c-1", {"position": {"frame": "wgs84",
                                             "latitude_deg": target_lat,
                                             "longitude_deg": HOME.longitude_deg,
                                             "relative_altitude_m": 4.0}},
                        HOME, ModelLimits(), 0.0, 0)
        self.assertAlmostEqual(task.goal_north, 20.0, places=2)
        self.assertAlmostEqual(task.goal_east, 0.0, places=3)
        self.assertAlmostEqual(task.goal_up, 4.0, places=6)

    def test_wgs84_and_enu_agree(self):
        lat = HOME.latitude_deg + 15.0 / 111_320.0
        lon = HOME.longitude_deg + 15.0 / (111_320.0 * 0.8474)
        via_geo = GotoTask("a", {"position": {"frame": "wgs84", "latitude_deg": lat,
                                              "longitude_deg": lon}},
                           HOME, ModelLimits(), 0.0, 0)
        east, north, _ = geo_to_enu(HOME, lat, lon, None)
        self.assertAlmostEqual(via_geo.goal_east, east, places=6)
        self.assertAlmostEqual(via_geo.goal_north, north, places=6)


class Converge(unittest.TestCase):
    def test_task_arrives_and_reports_finishing_at_100(self):
        physics, now = airborne()
        task = GotoTask("c-1", {"position": {"frame": "enu", "east_m": 6.0,
                                             "north_m": 0.0, "up_m": 2.5},
                                "speed_m_s": 2.0},
                        HOME, ModelLimits(), now, int(now * 1000))
        task.begin(physics)
        percents = []
        for _ in range(int(60.0 / 0.02)):
            now += 0.02
            physics.tick(0.02, now)
            outcome = task.update(physics, now)
            if task.phase != "finishing":
                self.assertLess(task.percent, 100.0)
            percents.append(task.percent)
            if outcome == "arrived":
                break
        self.assertEqual(outcome, "arrived")
        self.assertEqual(task.phase, "finishing")
        self.assertEqual(task.percent, 100.0)
        self.assertLessEqual(abs(physics.up - 2.5), ModelLimits().goto_acceptance_radius_m)
        self.assertLessEqual(physics.horizontal_distance_to(6.0, 0.0),
                             ModelLimits().goto_acceptance_radius_m)
        self.assertEqual(percents, sorted(percents), "progress must not go backwards")

    def test_cancel_hovers_on_the_spot(self):
        physics, now = airborne()
        task = GotoTask("c-1", {"position": {"frame": "enu", "east_m": 90.0,
                                             "north_m": 0.0, "up_m": 2.5},
                                "speed_m_s": 3.0},
                        HOME, ModelLimits(), now, int(now * 1000))
        task.begin(physics)
        for _ in range(50):
            now += 0.02
            physics.tick(0.02, now)
            task.update(physics, now)
        task.cancel(physics)
        self.assertEqual(task.update(physics, now), "cancelled")
        self.assertEqual(physics.mode, "HOLD")
        for _ in range(80):
            now += 0.02
            physics.tick(0.02, now)
        self.assertLess(abs(physics.ve) + abs(physics.vn), 0.1)

    def test_timeout_is_reported(self):
        physics, now = airborne()
        task = GotoTask("c-1", {"position": {"frame": "enu", "east_m": 400.0,
                                             "north_m": 0.0, "up_m": 2.5},
                                "speed_m_s": 0.5},
                        HOME, ModelLimits(), now, int(now * 1000), timeout_s=1.0)
        task.begin(physics)
        outcome = "running"
        for _ in range(int(3.0 / 0.02)):
            now += 0.02
            physics.tick(0.02, now)
            outcome = task.update(physics, now)
            if outcome != "running":
                break
        self.assertEqual(outcome, "timeout")

    def test_state_block_is_contract_legal(self):
        physics, now = airborne()
        task = GotoTask("c-1", {"position": {"frame": "enu", "east_m": 5.0,
                                             "north_m": 0.0, "up_m": 2.5}},
                        HOME, ModelLimits(), now, int(now * 1000))
        task.begin(physics)
        block = task.state_block(now)
        self.assertEqual(block["action"], "goto")
        self.assertIn(block["phase"], ("starting", "executing", "finishing"))
        self.assertTrue(0.0 <= block["percent"] <= 100.0)
        self.assertIsInstance(block["started_at_ms"], int)


if __name__ == "__main__":
    unittest.main()
