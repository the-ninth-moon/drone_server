"""Configuration for the simulated vehicle agent (protocol v2.0).

JSON rather than YAML so the simulator stays dependency-free. Every value can be
overridden on the command line. Ranges are validated against the contract here,
so an agent that starts is an agent whose ``hello`` is schema-legal.
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from .physics import Home, ModelLimits

DEFAULT_RATES = {"hello_hz": 1.0, "state_hz": 10.0, "gps_hz": 5.0, "battery_hz": 1.0}
DEFAULT_TIMING = {"window_ms": 300, "window_period_ms": 100, "lease_ttl_ms": 3000}
DEFAULT_IMPAIRMENT = {"loss": 0.0, "latency_ms": 0.0, "seed": None}


@lru_cache(maxsize=8)
def _resolve(host: str) -> str:
    try:
        return socket.gethostbyname(host)
    except OSError:
        return host


@dataclass(frozen=True)
class Config:
    drone_id: str = "sim-drone-01"
    hub_host: str = "127.0.0.1"
    hub_port: int = 8081
    local_port: int = 8090
    vehicle_model: str = "SimUAV"
    vehicle_firmware: str = "sim-2.1.0"
    vehicle_serial: str = "SIM-0001"
    hostname: str = "sim-uav-01"
    home: Home = field(default_factory=Home)
    limits: ModelLimits = field(default_factory=ModelLimits)
    goto_frames: tuple = ("wgs84", "enu")
    rates: dict = field(default_factory=lambda: dict(DEFAULT_RATES))
    timing: dict = field(default_factory=lambda: dict(DEFAULT_TIMING))
    impairment: dict = field(default_factory=lambda: dict(DEFAULT_IMPAIRMENT))
    battery_capacity_mah: float = 5000.0
    battery_initial_percent: float = 100.0
    failsafe: bool = False
    events: bool = True
    status_interval_s: float = 1.0
    discrete_timeout_s: float = 8.0
    task_timeout_s: float = 180.0
    # v2.1: per-action result deadline advertised in capabilities (B418).
    # Empty by default so the wire stays byte-identical to v2.0.
    action_timeout_ms: dict = field(default_factory=dict)
    goto_min_altitude_m: float = 0.5
    goto_max_altitude_m: float = 120.0

    # -- derived -----------------------------------------------------------

    @property
    def hub_addr(self) -> str:
        return _resolve(self.hub_host)

    @property
    def window_valid_s(self) -> float:
        return self.timing["window_ms"] / 1000.0

    @property
    def window_period_s(self) -> float:
        return self.timing["window_period_ms"] / 1000.0

    @property
    def report_link(self) -> bool:
        return bool(self.impairment["loss"] or self.impairment["latency_ms"])

    def capabilities(self) -> dict:
        limits = self.limits
        capabilities = {
            "arm": {},
            "disarm": {},
            "takeoff": {
                "relative_altitude_m": {
                    "min": limits.takeoff_min_relative_altitude_m,
                    "max": limits.takeoff_max_relative_altitude_m,
                },
            },
            "land": {},
            "velocity": {
                "max_forward_m_s": limits.max_forward_m_s,
                "max_right_m_s": limits.max_right_m_s,
                "max_up_m_s": limits.max_up_m_s,
                "max_yaw_rate_deg_s": limits.max_yaw_rate_deg_s,
            },
            "goto": {
                "frames": list(self.goto_frames),
                "max_distance_m": limits.goto_max_distance_m,
                "max_speed_m_s": limits.goto_max_speed_m_s,
                "acceptance_radius_m": limits.goto_acceptance_radius_m,
                # v2.1: altitude envelope, checked by the agent and by the Hub.
                "relative_altitude_m": {
                    "min": self.goto_min_altitude_m,
                    "max": self.goto_max_altitude_m,
                },
            },
            "abort": {},
        }
        # v2.1 (B418): advertise a per-action deadline only when configured.
        for action, timeout_ms in self.action_timeout_ms.items():
            if action in capabilities:
                capabilities[action]["timeout_ms"] = int(timeout_ms)
        return capabilities

    def action_timeout_s(self, action: str) -> float:
        """Result deadline for one discrete action, in seconds (B418)."""
        timeout_ms = self.action_timeout_ms.get(action)
        if isinstance(timeout_ms, int):
            return timeout_ms / 1000.0
        return self.discrete_timeout_s

    def reports(self) -> list:
        groups = ["facts", "pose", "battery", "gps", "home", "task"]
        if self.report_link:
            groups.append("link")
        return groups

    def hello_data(self) -> dict:
        serial = {}
        if self.vehicle_serial:
            serial["serial"] = self.vehicle_serial
        return {
            "role": "vehicle_agent",
            "vehicle": {"model": self.vehicle_model,
                        "firmware": self.vehicle_firmware, **serial},
            "hostname": self.hostname,
            "capabilities": self.capabilities(),
            "reports": self.reports(),
            "events": self.events,
            "timing": {
                "window_ms": self.timing["window_ms"],
                "window_period_ms": self.timing["window_period_ms"],
                "lease_ttl_ms": self.timing["lease_ttl_ms"],
            },
        }

    # -- validation --------------------------------------------------------

    def validate(self) -> None:
        if not (1 <= len(self.drone_id) <= 64) or not self.drone_id[:1].isalnum():
            raise ValueError("drone_id must start with a letter/digit, at most 64 chars")
        if not self.drone_id.islower() and any(c.isupper() for c in self.drone_id):
            raise ValueError("drone_id must be lowercase (contract pattern)")
        if not (0 < self.hub_port < 65536) or not (0 <= self.local_port < 65536):
            raise ValueError("hub_port must be 1..65535 and local_port 0..65535")
        timing = self.timing
        if not 100 <= timing["window_ms"] <= 1000:
            raise ValueError("timing.window_ms must be within 100..1000")
        if not 20 <= timing["window_period_ms"] <= 500:
            raise ValueError("timing.window_period_ms must be within 20..500")
        if timing["window_period_ms"] >= timing["window_ms"]:
            raise ValueError("timing.window_period_ms must be below window_ms")
        if not 500 <= timing["lease_ttl_ms"] <= 10000:
            raise ValueError("timing.lease_ttl_ms must be within 500..10000")
        limits = self.limits
        if not 0.1 <= limits.takeoff_min_relative_altitude_m \
                < limits.takeoff_max_relative_altitude_m <= 120:
            raise ValueError("takeoff limits must satisfy 0.1 <= min < max <= 120")
        for name in ("max_forward_m_s", "max_right_m_s", "max_up_m_s"):
            if not 0 < getattr(limits, name) <= 30:
                raise ValueError("%s must be within (0, 30]" % name)
        if not 0 < limits.max_yaw_rate_deg_s <= 360:
            raise ValueError("max_yaw_rate_deg_s must be within (0, 360]")
        if not limits.goto_acceptance_radius_m < limits.goto_max_distance_m:
            raise ValueError("goto acceptance_radius_m must be below max_distance_m")
        if not self.goto_frames or set(self.goto_frames) - {"wgs84", "enu"}:
            raise ValueError("goto_frames must be a non-empty subset of wgs84/enu")
        if not -90 < self.home.latitude_deg < 90:
            raise ValueError("home latitude must be within (-90, 90)")
        if not -180 <= self.home.longitude_deg <= 180:
            raise ValueError("home longitude must be within [-180, 180]")
        if not 0.0 <= self.impairment["loss"] <= 1.0:
            raise ValueError("impairment.loss must be within [0, 1]")
        if not 0.0 <= self.impairment["latency_ms"] <= 2000:
            raise ValueError("impairment.latency_ms must be within 0..2000")
        if not 0 < self.battery_initial_percent <= 100:
            raise ValueError("battery_initial_percent must be within (0, 100]")
        discrete_actions = ("arm", "disarm", "takeoff", "land", "velocity", "abort")
        for action, timeout_ms in self.action_timeout_ms.items():
            if action not in discrete_actions:
                raise ValueError(
                    "action_timeout_ms only applies to discrete actions, not %r"
                    % (action,))
            if not 1000 <= timeout_ms <= 120000:
                raise ValueError(
                    "action_timeout_ms.%s must be within 1000..120000" % action)
        if not 0.1 <= self.goto_min_altitude_m < self.goto_max_altitude_m <= 120:
            raise ValueError(
                "goto altitude bounds must satisfy 0.1 <= min < max <= 120")


def _section(raw: dict, name: str) -> dict:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ValueError("%s must be a JSON object" % name)
    return value


def _float(data: dict, key: str, default: float) -> float:
    try:
        return float(data.get(key, default))
    except (TypeError, ValueError) as exc:
        raise ValueError("%s must be a number" % key) from exc


def _limits(raw: dict) -> ModelLimits:
    default = ModelLimits()
    return ModelLimits(
        max_forward_m_s=_float(raw, "max_forward_m_s", default.max_forward_m_s),
        max_right_m_s=_float(raw, "max_right_m_s", default.max_right_m_s),
        max_up_m_s=_float(raw, "max_up_m_s", default.max_up_m_s),
        max_yaw_rate_deg_s=_float(raw, "max_yaw_rate_deg_s", default.max_yaw_rate_deg_s),
        takeoff_min_relative_altitude_m=_float(
            raw, "takeoff_min_relative_altitude_m",
            default.takeoff_min_relative_altitude_m),
        takeoff_max_relative_altitude_m=_float(
            raw, "takeoff_max_relative_altitude_m",
            default.takeoff_max_relative_altitude_m),
        climb_rate_m_s=_float(raw, "climb_rate_m_s", default.climb_rate_m_s),
        descent_rate_m_s=_float(raw, "descent_rate_m_s", default.descent_rate_m_s),
        velocity_time_constant_s=_float(
            raw, "velocity_time_constant_s", default.velocity_time_constant_s),
        goto_max_distance_m=_float(raw, "goto_max_distance_m", default.goto_max_distance_m),
        goto_max_speed_m_s=_float(raw, "goto_max_speed_m_s", default.goto_max_speed_m_s),
        goto_acceptance_radius_m=_float(
            raw, "goto_acceptance_radius_m", default.goto_acceptance_radius_m),
    )


def from_dict(raw: dict) -> Config:
    home = _section(raw, "home")
    vehicle = _section(raw, "vehicle")
    rates = dict(DEFAULT_RATES)
    rates.update({key: _float(_section(raw, "rates"), key, value)
                  for key, value in DEFAULT_RATES.items()})
    timing = dict(DEFAULT_TIMING)
    timing.update({key: int(_float(_section(raw, "timing"), key, value))
                   for key, value in DEFAULT_TIMING.items()})
    impairment = dict(DEFAULT_IMPAIRMENT)
    source = _section(raw, "impairment")
    impairment["loss"] = _float(source, "loss", impairment["loss"])
    impairment["latency_ms"] = _float(source, "latency_ms", impairment["latency_ms"])
    seed = source.get("seed")
    impairment["seed"] = None if seed is None else int(seed)

    frames = raw.get("goto_frames")
    if frames is None:
        frames = ("wgs84", "enu")
    elif not isinstance(frames, list):
        raise ValueError("goto_frames must be an array")

    failsafe = raw.get("failsafe", False)
    if not isinstance(failsafe, bool):
        raise ValueError("failsafe must be a boolean")

    action_timeout_ms = {}
    raw_timeouts = raw.get("action_timeout_ms", {})
    if not isinstance(raw_timeouts, dict):
        raise ValueError("action_timeout_ms must be a JSON object")
    for action, value in raw_timeouts.items():
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("action_timeout_ms.%s must be an integer" % (action,))
        action_timeout_ms[str(action)] = int(value)

    config = Config(
        drone_id=str(raw.get("drone_id", Config.drone_id)),
        hub_host=str(raw.get("hub_host", Config.hub_host)),
        hub_port=int(raw.get("hub_port", Config.hub_port)),
        local_port=int(raw.get("local_port", Config.local_port)),
        vehicle_model=str(vehicle.get("model", Config.vehicle_model)),
        vehicle_firmware=str(vehicle.get("firmware", Config.vehicle_firmware)),
        vehicle_serial=str(vehicle.get("serial", Config.vehicle_serial)),
        hostname=str(raw.get("hostname", Config.hostname)),
        home=Home(
            latitude_deg=_float(home, "latitude_deg", Home.latitude_deg),
            longitude_deg=_float(home, "longitude_deg", Home.longitude_deg),
            altitude_m=_float(home, "altitude_m", Home.altitude_m),
        ),
        limits=_limits(_section(raw, "limits")),
        goto_frames=tuple(frames),
        rates=rates,
        timing=timing,
        impairment=impairment,
        battery_capacity_mah=_float(raw, "battery_capacity_mah", Config.battery_capacity_mah),
        battery_initial_percent=_float(raw, "battery_initial_percent",
                                       Config.battery_initial_percent),
        failsafe=failsafe,
        events=bool(raw.get("events", True)),
        status_interval_s=_float(raw, "status_interval_s", Config.status_interval_s),
        discrete_timeout_s=_float(raw, "discrete_timeout_s", Config.discrete_timeout_s),
        task_timeout_s=_float(raw, "task_timeout_s", Config.task_timeout_s),
        action_timeout_ms=action_timeout_ms,
        goto_min_altitude_m=_float(raw, "goto_min_altitude_m", Config.goto_min_altitude_m),
        goto_max_altitude_m=_float(raw, "goto_max_altitude_m", Config.goto_max_altitude_m),
    )
    config.validate()
    return config


def load(path: str | Path) -> Config:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("configuration root must be a JSON object")
    return from_dict(payload)


def with_overrides(config: Config, **changes: Any) -> Config:
    """Apply non-``None`` overrides; nested dicts are merged, not replaced."""
    cleaned = {key: value for key, value in changes.items() if value is not None}
    for section in ("rates", "timing", "impairment"):
        if section in cleaned:
            merged = dict(getattr(config, section))
            merged.update(cleaned.pop(section))
            cleaned[section] = merged
    updated = replace(config, **cleaned)
    updated.validate()
    return updated
