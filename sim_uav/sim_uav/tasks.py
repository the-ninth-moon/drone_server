"""Long-running task state machine: ``goto`` (behavior.md §4, contract §5.6).

A task is the v2 answer to "commands that outlive the 8 s discrete timeout".
The agent acks immediately, reports progress through ``state.task`` (no extra
message type) and sends exactly one terminal ``result``.

Guidance is a proportional controller on the remaining distance with a speed
cap and an acceptance radius. It is not a flight controller -- it is the
reference behaviour a real adapter has to be at least as good as.
"""
from __future__ import annotations

import math

from . import contract
from .physics import Home, ModelLimits, geo_to_enu

DEFAULT_TIMEOUT_S = 180.0


class GotoTask:
    """One ``goto`` execution. ``update`` is the only thing that moves it."""

    def __init__(self, request_id: str, params: dict, home: Home,
                 limits: ModelLimits, now: float, started_at_ms: int,
                 timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        position = params["position"]
        frame = position["frame"]
        if frame == "wgs84":
            east, north, up = geo_to_enu(
                home,
                position["latitude_deg"],
                position["longitude_deg"],
                position.get("relative_altitude_m"),
            )
        else:
            east, north, up = position["east_m"], position["north_m"], position["up_m"]
        self.request_id = request_id
        self.frame = frame
        self.goal_east = east
        self.goal_north = north
        self.goal_up = up
        self.speed_m_s = min(float(params.get("speed_m_s") or limits.goto_max_speed_m_s),
                             limits.goto_max_speed_m_s)
        self.yaw_deg = params.get("yaw_deg")
        self.radius = limits.goto_acceptance_radius_m
        self.timeout_s = timeout_s
        self.started_at = now
        self.started_at_ms = started_at_ms
        self.phase = "starting"
        self.percent = 0.0
        self.arrived_at: float | None = None
        self.cancelled = False
        self.initial_distance = 0.0

    # -- lifecycle ---------------------------------------------------------

    def begin(self, physics) -> None:
        if self.goal_up is None:
            # wgs84 target without an altitude: hold the current one (§5.6).
            self.goal_up = physics.up
        self.initial_distance = max(
            physics.horizontal_distance_to(self.goal_east, self.goal_north), 1e-3)
        physics.start_goto(self.goal_east, self.goal_north, self.goal_up, self.yaw_deg)

    def update(self, physics, now: float) -> str:
        """Drive one tick. Returns ``running``, ``arrived`` or ``timeout``."""
        if self.cancelled:
            return "cancelled"
        if self.arrived_at is not None:
            return "arrived"

        distance = physics.horizontal_distance_to(self.goal_east, self.goal_north)
        height_error = self.goal_up - physics.up

        if distance <= self.radius and abs(height_error) <= self.radius:
            self._stop(physics)
            self.phase = "finishing"
            self.percent = 100.0
            self.arrived_at = now
            return "arrived"

        self._guide(physics, distance, height_error)
        self._advance_progress(distance, now)
        if now - self.started_at > self.timeout_s:
            self._stop(physics)
            return "timeout"
        return "running"

    def cancel(self, physics) -> None:
        self.cancelled = True
        self._stop(physics)

    def _stop(self, physics) -> None:
        physics.hover()

    def _guide(self, physics, distance: float, height_error: float) -> None:
        delta_east = self.goal_east - physics.east
        delta_north = self.goal_north - physics.north
        speed = min(self.speed_m_s, max(0.3, 1.2 * distance))
        if distance > 1e-6:
            east_speed = delta_east / distance * speed
            north_speed = delta_north / distance * speed
        else:
            east_speed = north_speed = 0.0
        up_speed = max(-0.6, min(0.6, height_error))
        physics.set_goto_velocity(east_speed, north_speed, up_speed)

    def _advance_progress(self, distance: float, now: float) -> None:
        travelled = 1.0 - min(distance / self.initial_distance, 1.0)
        self.percent = max(self.percent, travelled * 100.0)
        if distance <= 2.0 * self.radius:
            self.phase = "finishing"
        elif now - self.started_at > 0.4:
            self.phase = "executing"
        # A group at 100 percent is only legal in the finishing phase
        # (contract semantics), so clamp the executing phase just below it.
        if self.phase != "finishing":
            self.percent = min(self.percent, 99.0)

    # -- reporting ---------------------------------------------------------

    def state_block(self, now: float) -> dict:
        return {
            "age_ms": 0,
            "id": self.request_id,
            "action": "goto",
            "phase": self.phase,
            "percent": round(self.percent, 1),
            "started_at_ms": self.started_at_ms,
        }

    def result_data(self, status: str, code: str, message: str,
                    now: float) -> dict:
        return contract.result_data(
            self.request_id, status, code, message,
            elapsed_ms=int((now - self.started_at) * 1000),
        )
