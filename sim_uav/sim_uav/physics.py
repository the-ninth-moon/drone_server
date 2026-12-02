"""Flight physics for the simulated vehicle (protocol v2 reference behaviour).

The model is deliberately simple but *honest*: the observable facts
(armed / in_air / landed / altitude / ENU velocity / heading / battery) are
always consistent with the commands the agent accepted. It is a point mass with
a first-order velocity response, a vertical takeoff/landing profile, a heading
integrator and battery drain.

Frames (contract §10):
* body velocity is FRD -- ``forward`` along the nose, ``right``, ``up``;
* ENU velocities are ``east``/``north``/``up`` in metres per second;
* heading ``phi`` is clockwise from north, so the forward unit vector in ENU is
  ``(sin phi, cos phi)``.
* angles are degrees on the wire; radians are internal only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

METERS_PER_DEGREE_LAT = 111_320.0
VELOCITY_READY_VERTICAL_SPEED = 0.35
VELOCITY_READY_HOLD_S = 0.5
AIRBORNE_EPSILON_M = 0.05


@dataclass(frozen=True)
class ModelLimits:
    max_forward_m_s: float = 3.0
    max_right_m_s: float = 3.0
    max_up_m_s: float = 1.0
    max_yaw_rate_deg_s: float = 90.0
    takeoff_min_relative_altitude_m: float = 0.5
    takeoff_max_relative_altitude_m: float = 20.0
    climb_rate_m_s: float = 1.0
    descent_rate_m_s: float = 0.8
    velocity_time_constant_s: float = 0.25
    goto_max_distance_m: float = 500.0
    goto_max_speed_m_s: float = 3.0
    goto_acceptance_radius_m: float = 1.0

    @property
    def max_yaw_rate_rad_s(self) -> float:
        return math.radians(self.max_yaw_rate_deg_s)


@dataclass(frozen=True)
class Home:
    latitude_deg: float = 32.04
    longitude_deg: float = 118.78
    altitude_m: float = 12.0


def enu_to_geo(home: Home, east_m: float, north_m: float, up_m: float) -> dict:
    """Local tangent plane -> WGS84. Good to a few metres over a few km."""
    latitude = home.latitude_deg + north_m / METERS_PER_DEGREE_LAT
    scale = max(math.cos(math.radians(home.latitude_deg)), 1e-6)
    longitude = home.longitude_deg + east_m / (METERS_PER_DEGREE_LAT * scale)
    return {
        "latitude_deg": latitude,
        "longitude_deg": longitude,
        "absolute_altitude_m": home.altitude_m + up_m,
    }


def geo_to_enu(home: Home, latitude_deg: float, longitude_deg: float,
               relative_altitude_m: float | None) -> tuple:
    """WGS84 -> local ENU about ``home`` (the inverse of :func:`enu_to_geo`)."""
    north = (latitude_deg - home.latitude_deg) * METERS_PER_DEGREE_LAT
    scale = max(math.cos(math.radians(home.latitude_deg)), 1e-6)
    east = (longitude_deg - home.longitude_deg) * METERS_PER_DEGREE_LAT * scale
    return east, north, relative_altitude_m


class VehiclePhysics:
    """State machine + kinematics for one simulated vehicle."""

    def __init__(self, limits: ModelLimits = ModelLimits(), home: Home = Home(),
                 *, battery_capacity_mah: float = 5000.0,
                 battery_initial_percent: float = 100.0,
                 failsafe: bool = False) -> None:
        self.limits = limits
        self.home = home
        self.battery_capacity_mah = battery_capacity_mah
        self.battery_initial_percent = battery_initial_percent
        self.failsafe = failsafe

        self.armed = False
        self.in_air = False
        self.landed = True
        self.mode = "STANDBY"
        self.control_active = False

        self.east = 0.0
        self.north = 0.0
        self.up = 0.0
        self.ve = 0.0
        self.vn = 0.0
        self.vu = 0.0
        self.yaw_rad = 0.0

        self.battery_percent = battery_initial_percent
        self.battery_current_a = 0.6
        self._drained_mah = 0.0

        self._target_forward = 0.0
        self._target_right = 0.0
        self._target_up = 0.0
        self._target_yaw_rad_s = 0.0
        self._goal_east = 0.0
        self._goal_north = 0.0
        self._goal_alt = 0.0
        self._goto_ve = 0.0
        self._goto_vn = 0.0
        self._goto_vu = 0.0
        self._goal_yaw: float | None = None
        self._takeoff_target = 0.0
        self._stable_since: float | None = None

    # -- operator-facing actions ------------------------------------------

    def arm(self) -> None:
        self.armed = True
        self.mode = "HOLD"

    def disarm(self) -> None:
        self.armed = False
        self.mode = "STANDBY"
        self.control_active = False
        self.clear_targets()

    def takeoff(self, relative_altitude_m: float) -> None:
        self._takeoff_target = relative_altitude_m
        self.mode = "AUTO_TAKEOFF"
        self.control_active = False
        self.clear_targets()

    def land(self) -> None:
        self.mode = "AUTO_LAND"
        self.control_active = False
        self.clear_targets()

    def start_velocity_control(self) -> None:
        self.control_active = True
        self.mode = "OFFBOARD"
        self.clear_targets()

    def stop_velocity_control(self) -> None:
        self.control_active = False
        if self.mode == "OFFBOARD":
            self.mode = "HOLD"
        self.clear_targets()

    def set_body_velocity(self, forward: float, right: float, up: float,
                          yaw_rate_deg_s: float) -> None:
        self._target_forward = _clamp(forward, self.limits.max_forward_m_s)
        self._target_right = _clamp(right, self.limits.max_right_m_s)
        self._target_up = _clamp(up, self.limits.max_up_m_s)
        self._target_yaw_rad_s = _clamp(math.radians(yaw_rate_deg_s),
                                        self.limits.max_yaw_rate_rad_s)

    def start_goto(self, east_m: float, north_m: float, up_m: float,
                   yaw_deg: float | None) -> None:
        self.control_active = False
        self.mode = "GOTO"
        self._goal_east = east_m
        self._goal_north = north_m
        self._goal_alt = up_m
        self._goal_yaw = None if yaw_deg is None else math.radians(yaw_deg)
        self._reset_body_targets()
        self._goto_ve = self._goto_vn = self._goto_vu = 0.0

    def set_goto_velocity(self, east: float, north: float, up: float) -> None:
        """Guidance output for GOTO; clamped to the same envelope as body control."""
        limit = self.limits.max_forward_m_s
        self._goto_ve = _clamp(east, limit)
        self._goto_vn = _clamp(north, limit)
        self._goto_vu = _clamp(up, self.limits.max_up_m_s)

    def hover(self) -> None:
        """Abort motion but stay airborne (behavior B303/B409)."""
        self.control_active = False
        self.mode = "HOLD" if self.in_air else "STANDBY"
        if self._goal_yaw is not None:
            self._goal_yaw = None
        self.clear_targets()

    def zero_velocity(self) -> None:
        """Command zero on every axis; the airframe decays, it does not teleport."""
        self.clear_targets()
        self._goal_yaw = None

    def clear_targets(self) -> None:
        self._reset_body_targets()
        self._goto_ve = self._goto_vn = self._goto_vu = 0.0

    # -- simulation --------------------------------------------------------

    def tick(self, dt: float, now: float) -> None:
        if dt <= 0.0:
            return
        if self.mode == "AUTO_TAKEOFF":
            self._tick_takeoff(dt)
        elif self.mode == "AUTO_LAND":
            self._tick_land(dt)
        else:
            self._tick_velocity(dt)
        self._integrate(dt)
        self._drain_battery(dt)
        self._update_airborne()

    def _tick_takeoff(self, dt: float) -> None:
        remaining = self._takeoff_target - self.up
        self.ve = self.vn = 0.0
        if remaining > 1e-6:
            self.vu = min(self.limits.climb_rate_m_s, remaining / dt)
            self.up += self.vu * dt
        if self.up >= self._takeoff_target - 1e-6:
            self.up = self._takeoff_target
            self.vu = 0.0
            self.mode = "HOLD"

    def _tick_land(self, dt: float) -> None:
        self.ve = self.vn = 0.0
        self.vu = -self.limits.descent_rate_m_s
        self.up += self.vu * dt
        if self.up <= 0.0:
            self.up = 0.0
            self.vu = 0.0
            self.in_air = False
            self.landed = True
            self.armed = False
            self.control_active = False
            self.mode = "STANDBY"

    def _tick_velocity(self, dt: float) -> None:
        if self.armed and self.in_air:
            if self.mode == "GOTO":
                target = (self._goto_ve, self._goto_vn, self._goto_vu)
            else:
                phi = self.yaw_rad
                target = (
                    self._target_forward * math.sin(phi) + self._target_right * math.cos(phi),
                    self._target_forward * math.cos(phi) - self._target_right * math.sin(phi),
                    self._target_up,
                )
            if self.control_active:
                self.yaw_rad += self._target_yaw_rad_s * dt
            elif self._goal_yaw is not None:
                self._turn_towards(self._goal_yaw, dt)
        else:
            target = (0.0, 0.0, 0.0)
        alpha = 1.0 - math.exp(-dt / max(self.limits.velocity_time_constant_s, 1e-3))
        self.ve += (target[0] - self.ve) * alpha
        self.vn += (target[1] - self.vn) * alpha
        self.vu += (target[2] - self.vu) * alpha
        self.yaw_rad = (self.yaw_rad + math.pi) % (2.0 * math.pi) - math.pi

    def _turn_towards(self, goal: float, dt: float) -> None:
        error = math.atan2(math.sin(goal - self.yaw_rad), math.cos(goal - self.yaw_rad))
        step = self.limits.max_yaw_rate_rad_s * dt
        self.yaw_rad += _clamp(error, step)
        if abs(error) <= step:
            self._goal_yaw = None

    def _integrate(self, dt: float) -> None:
        self.east += self.ve * dt
        self.north += self.vn * dt
        self.up += self.vu * dt
        if self.up <= 0.0:
            self.up = 0.0
            if self.vu < 0.0:
                self.vu = 0.0

    def _update_airborne(self) -> None:
        # in_air and landed are never true at once (contract §5.10).
        if self.up > AIRBORNE_EPSILON_M:
            self.in_air = True
            self.landed = False
        elif self.up <= 0.0 and not self.in_air:
            self.landed = True

    def _drain_battery(self, dt: float) -> None:
        speed = math.sqrt(self.ve * self.ve + self.vn * self.vn + self.vu * self.vu)
        self.battery_current_a = (3.0 + 10.0 * speed) if self.armed else 0.6
        self._drained_mah += self.battery_current_a * dt / 3600.0
        used = self._drained_mah / max(self.battery_capacity_mah, 1.0) * 100.0
        self.battery_percent = max(0.0, self.battery_initial_percent - used)

    # -- observable --------------------------------------------------------

    def readiness(self, now: float) -> bool:
        """May manual velocity control start? (stability gate, contract §5.6)"""
        if self.failsafe or not self.armed or not self.in_air:
            self._stable_since = None
            return False
        if abs(self.vu) > VELOCITY_READY_VERTICAL_SPEED:
            self._stable_since = None
            return False
        if self._stable_since is None:
            self._stable_since = now
        return now - self._stable_since >= VELOCITY_READY_HOLD_S

    def gps(self) -> dict:
        fix = enu_to_geo(self.home, self.east, self.north, self.up)
        fix.update({"fix_type": 3, "satellites": 14, "hdop": 0.8})
        return fix

    @property
    def heading_deg(self) -> float:
        heading = math.degrees(self.yaw_rad) % 360.0
        return 0.0 if heading >= 360.0 - 1e-9 else heading

    @property
    def armable(self) -> bool:
        return (not self.armed) and self.landed and not self.in_air \
            and self.battery_percent > 10.0

    @property
    def battery_voltage_v(self) -> float:
        return 13.2 + 3.6 * (self.battery_percent / 100.0)

    def position_enu(self) -> dict:
        return {"east": self.east, "north": self.north, "up": self.up}

    def velocity_enu(self) -> dict:
        return {"east": self.ve, "north": self.vn, "up": self.vu}

    def horizontal_distance_to(self, east_m: float, north_m: float) -> float:
        return math.hypot(east_m - self.east, north_m - self.north)

    def _reset_body_targets(self) -> None:
        self._target_forward = 0.0
        self._target_right = 0.0
        self._target_up = 0.0
        self._target_yaw_rad_s = 0.0


def _clamp(value: float, limit: float) -> float:
    limit = abs(limit)
    return max(-limit, min(limit, value))
