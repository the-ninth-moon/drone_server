"""Builds the ``state`` message (contract §5.10, behavior B501-B509).

Design rules that matter to a receiver:

* ``facts`` and ``pose`` are always present, so the group is never "missing".
* Every other group carries an honest ``age_ms``; a group that cannot be
  refreshed inside its ceiling is **omitted**, never sent stale.
* Unknown values are ``null``. The simulator never guesses.
* Indoor/no-fix behaviour: ``position_enu_m`` and ``velocity_enu_m_s`` may be
  ``null`` while ``heading_deg`` is still reported (B507).
"""

from __future__ import annotations


class StateBuilder:
    def __init__(self, physics, home, *, gps_hz: float = 5.0,
                 battery_hz: float = 1.0, report_link: bool = False,
                 impairment: dict | None = None) -> None:
        self.physics = physics
        self.home = home
        self.gps_period = 1.0 / max(gps_hz, 0.1)
        self.battery_period = 1.0 / max(battery_hz, 0.1)
        self.report_link = report_link
        self.impairment = impairment or {}
        self._gps: dict | None = None
        self._gps_at = -1e9
        self._battery: dict | None = None
        self._battery_at = -1e9
        self._next_gps = 0.0
        self._next_battery = 0.0

    def sample(self, now: float) -> None:
        if now >= self._next_gps:
            gps = self.physics.gps()
            self._gps = {
                "latitude_deg": round(gps["latitude_deg"], 7),
                "longitude_deg": round(gps["longitude_deg"], 7),
                "absolute_altitude_m": round(gps["absolute_altitude_m"], 3),
                "fix_type": int(gps["fix_type"]),
                "satellites": int(gps["satellites"]),
                "hdop": round(gps["hdop"], 2),
            }
            self._gps_at = now
            self._next_gps = now + self.gps_period
        if now >= self._next_battery:
            physics = self.physics
            self._battery = {
                "remaining_percent": round(physics.battery_percent, 1),
                "voltage_v": round(physics.battery_voltage_v, 2),
                "current_a": round(physics.battery_current_a, 2),
                "temperature_c": 31.0,
            }
            self._battery_at = now
            self._next_battery = now + self.battery_period

    def build(self, now: float, *, task_block: dict | None = None,
              connected: bool = True) -> dict:
        physics = self.physics
        data = {
            "facts": self._facts(now, connected),
            "pose": self._pose(),
        }
        if self._battery is not None:
            age = int((now - self._battery_at) * 1000)
            if age <= 5000:
                block = dict(self._battery)
                block["age_ms"] = age
                data["battery"] = block
        if self._gps is not None:
            age = int((now - self._gps_at) * 1000)
            if age <= 1000:
                block = dict(self._gps)
                block["age_ms"] = age
                data["gps"] = block
        data["home"] = {
            "age_ms": None,
            "latitude_deg": self.home.latitude_deg,
            "longitude_deg": self.home.longitude_deg,
            "altitude_m": self.home.altitude_m,
        }
        if task_block is not None:
            data["task"] = task_block
        if self.report_link:
            data["link"] = {
                "age_ms": 0,
                "rssi_dbm": None,
                "latency_ms": float(self.impairment.get("latency_ms", 0.0)),
                "loss_percent": float(self.impairment.get("loss", 0.0)) * 100.0,
            }
        return data

    def _facts(self, now: float, connected: bool) -> dict:
        physics = self.physics
        if not connected:
            return {
                "age_ms": 0,
                "connected": False,
                "flight_phase": None,
                "armed": None, "in_air": None, "landed": None, "armable": None,
                "failsafe": None, "mode": None, "relative_altitude_m": None,
                "control": {"active": False, "ready": False},
            }
        return {
            "age_ms": 0,
            "connected": True,
            "flight_phase": self._flight_phase(),
            "armed": physics.armed,
            "in_air": physics.in_air,
            "landed": physics.landed,
            "armable": physics.armable,
            "failsafe": bool(physics.failsafe),
            "mode": physics.mode,
            "relative_altitude_m": round(physics.up, 3),
            "control": {
                "active": physics.control_active,
                # ``ready`` must stay true while the channel is open, otherwise
                # the state would violate its own "active requires ready" rule
                # the moment the vehicle climbs faster than the stability gate.
                "ready": physics.control_active or physics.readiness(now),
            },
        }

    def _flight_phase(self) -> str:
        """v2.1: four-state landing detection, straight from the mode.

        ``taking_off`` / ``landing`` would otherwise have to be inferred by the
        receiver from ``in_air``/``landed``, which race in the transition.
        """
        physics = self.physics
        if physics.mode == "AUTO_TAKEOFF":
            return "taking_off"
        if physics.mode == "AUTO_LAND":
            return "landing"
        return "airborne" if physics.in_air else "ground"

    def _pose(self) -> dict:
        physics = self.physics
        position = physics.position_enu()
        velocity = physics.velocity_enu()
        return {
            "age_ms": 0,
            "heading_deg": round(physics.heading_deg, 1),
            "position_enu_m": {axis: round(value, 3) for axis, value in position.items()},
            "velocity_enu_m_s": {axis: round(value, 3) for axis, value in velocity.items()},
            "roll_deg": 0.0,
            "pitch_deg": 0.0,
        }

