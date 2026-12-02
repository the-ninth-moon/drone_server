"""Physics/frame tests: the observable facts must follow the accepted commands."""

import math
import unittest

from sim_uav.physics import Home, ModelLimits, VehiclePhysics, enu_to_geo, geo_to_enu


class Frames(unittest.TestCase):
    def test_enu_geo_round_trip(self):
        home = Home(latitude_deg=32.04, longitude_deg=118.78, altitude_m=12.0)
        gps = enu_to_geo(home, 40.0, -25.0, 3.0)
        east, north, up = geo_to_enu(home, gps["latitude_deg"],
                                     gps["longitude_deg"], 3.0)
        self.assertAlmostEqual(east, 40.0, places=3)
        self.assertAlmostEqual(north, -25.0, places=3)
        self.assertAlmostEqual(gps["absolute_altitude_m"], 15.0, places=6)

    def test_geo_round_trip_at_high_latitude(self):
        home = Home(latitude_deg=68.5, longitude_deg=15.0, altitude_m=0.0)
        gps = enu_to_geo(home, 100.0, 100.0, 0.0)
        east, north, _ = geo_to_enu(home, gps["latitude_deg"], gps["longitude_deg"], 0.0)
        self.assertAlmostEqual(east, 100.0, places=2)
        self.assertAlmostEqual(north, 100.0, places=2)


class Flight(unittest.TestCase):
    def setUp(self):
        self.physics = VehiclePhysics()
        self.now = 0.0

    def run_for(self, seconds, step=0.02):
        for _ in range(int(seconds / step)):
            self.now += step
            self.physics.tick(step, self.now)

    def test_takeoff_reaches_altitude_and_holds(self):
        self.physics.arm()
        self.physics.takeoff(3.0)
        self.run_for(5.0)
        self.assertAlmostEqual(self.physics.up, 3.0, places=2)
        self.assertEqual(self.physics.mode, "HOLD")
        self.assertTrue(self.physics.in_air)
        self.assertFalse(self.physics.landed)

    def test_land_disarms_and_touches_down(self):
        self.physics.arm()
        self.physics.takeoff(2.0)
        self.run_for(4.0)
        self.physics.land()
        self.run_for(5.0)
        self.assertEqual(self.physics.up, 0.0)
        self.assertFalse(self.physics.in_air)
        self.assertTrue(self.physics.landed)
        self.assertFalse(self.physics.armed)

    def test_in_air_and_landed_are_never_both_true(self):
        self.physics.arm()
        self.physics.takeoff(1.0)
        for _ in range(400):
            self.now += 0.02
            self.physics.tick(0.02, self.now)
            self.assertFalse(self.physics.in_air and self.physics.landed)

    def test_heading_wraps_to_zero_not_360(self):
        self.physics.yaw_rad = -1e-12
        self.assertEqual(self.physics.heading_deg, 0.0)
        self.physics.yaw_rad = math.pi / 2
        self.assertAlmostEqual(self.physics.heading_deg, 90.0, places=6)

    def test_body_velocity_is_clamped_to_limits(self):
        limits = ModelLimits(max_forward_m_s=2.0, max_right_m_s=2.5,
                             max_up_m_s=0.5, max_yaw_rate_deg_s=45.0)
        physics = VehiclePhysics(limits=limits)
        physics.arm()
        physics.takeoff(2.0)
        physics.start_velocity_control()
        physics.set_body_velocity(10.0, -10.0, 10.0, 400.0)
        self.assertAlmostEqual(physics._target_forward, 2.0)
        self.assertAlmostEqual(physics._target_right, -2.5)
        self.assertAlmostEqual(physics._target_up, 0.5)
        self.assertAlmostEqual(physics._target_yaw_rad_s, math.radians(45.0))

    def test_vehicle_does_not_fly_when_disarmed(self):
        self.physics.set_body_velocity(3.0, 0.0, 0.0, 0.0)
        self.run_for(1.0)
        self.assertLess(abs(self.physics.ve), 1e-6)
        self.assertLess(abs(self.physics.east), 1e-6)

    def test_armable_requires_ground_and_battery(self):
        self.assertTrue(self.physics.armable)
        self.physics.arm()
        self.assertFalse(self.physics.armable)
        self.physics.disarm()
        self.physics.battery_percent = 5.0
        self.assertFalse(self.physics.armable)

    def test_hover_zeroes_commanded_velocity(self):
        self.physics.arm()
        self.physics.takeoff(2.0)
        self.run_for(3.0)
        self.physics.start_velocity_control()
        self.physics.set_body_velocity(1.0, 0.0, 0.0, 0.0)
        self.run_for(1.0)
        self.assertGreater(abs(self.physics.vn), 0.5)
        self.physics.hover()
        self.run_for(1.5)
        speed = math.hypot(self.physics.ve, self.physics.vn)
        self.assertLess(speed, 0.1)


if __name__ == "__main__":
    unittest.main()
