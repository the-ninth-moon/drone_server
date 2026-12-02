"""UDP Control Protocol v2.1 — shared, dependency-free contract implementation.

Wire version stays **2**: v2.1 is additive, so a v2.0 peer that omits the new
optional fields (`capabilities.<action>.timeout_ms`,
`capabilities.goto.relative_altitude_m`, `state.facts.flight_phase`, `x-`
actions/events/report groups) validates and behaves exactly as before.

This module is the **single executable truth** of the contract and is shared
verbatim by the reference vehicle agent (`sim_uav`) and the Hub
(`drone_server`). It imports nothing outside the standard library, so it can be
copied onto a companion computer and run on Python 3.8+.

Three layers, checked in this order, matching `docs/protocol/v2/validate.py`:

    wire       datagram framing: size, utf-8, json, nesting, duplicate keys
    schema     structure and closed enums
    semantics  stateless cross-field rules JSON Schema cannot express

Temporal rules (windows, lease, task lifecycle, retry, dedup) live in
`behavior.md` and are NOT implemented here.

Do not "improve" a rule locally: change the schema, the fixtures and this file
together (contract §14).
"""
from __future__ import annotations

import json
import math
import re
import uuid

WIRE_VERSION = 2
MAX_BYTES = 1200
MAX_DEPTH = 16
MAX_TIMESTAMP = 9007199254740991
MAX_SEQUENCE = 2147483647

MESSAGE_TYPES = (
    "hello", "bye", "window", "heartbeat", "authority", "command",
    "ack", "result", "velocity", "state", "event", "error",
)
ACTIONS = ("arm", "disarm", "takeoff", "land", "velocity", "goto", "abort")
STATUSES = (
    "success", "already_satisfied", "rejected", "failed", "cancelled", "unknown",
)
CODES = (
    "ACCEPTED", "ALREADY_SATISFIED", "UNSUPPORTED_VERSION", "UNSUPPORTED_MESSAGE",
    "UNSUPPORTED_ACTION", "BAD_MESSAGE", "OUT_OF_RANGE", "TARGET_MISMATCH",
    "SESSION_MISMATCH", "LEASE_BUSY", "LEASE_NOT_HELD", "LEASE_INVALID",
    "WINDOW_EXPIRED", "REQUEST_CONFLICT", "NOT_CONNECTED", "STATE_UNAVAILABLE",
    "NOT_ARMABLE", "NOT_ARMED", "NOT_AIRBORNE", "ALREADY_AIRBORNE", "NOT_LANDED",
    "CONTROL_NOT_READY", "CONTROL_INACTIVE", "LANDING_IN_PROGRESS", "BUSY",
    "RESOURCE_EXHAUSTED", "SERVICE_UNAVAILABLE", "EXECUTION_FAILED",
    "RESULT_UNKNOWN", "TASK_PREEMPTED", "TASK_TIMEOUT",
)
EVENT_CODES = (
    "HELLO_ACCEPTED", "LINK_LOST", "LINK_RESTORED", "AUTHORITY_GRANTED",
    "AUTHORITY_LOST", "ARMED", "DISARMED", "TAKEOFF_STARTED",
    "TAKEOFF_COMPLETED", "LANDING_STARTED", "LANDING_COMPLETED", "TASK_STARTED",
    "TASK_ARRIVED", "TASK_FAILED", "TASK_CANCELLED", "LOW_BATTERY",
    "FAILSAFE_ENGAGED", "FAILSAFE_CLEARED", "GPS_DEGRADED", "GPS_RESTORED",
    "CONTROL_OVERRUN",
)
REPORTS = ("facts", "pose", "battery", "gps", "home", "task", "link")
SEVERITIES = ("info", "warning", "critical")
FRAMES = ("wgs84", "enu")
PHASES = ("starting", "executing", "finishing")
BYE_REASONS = ("shutdown", "restart", "fatal", "operator")

ENVELOPE_FIELDS = (
    "version", "type", "drone_id", "session_id", "sequence", "timestamp_ms", "data",
)

# behavior.md §5: a group older than its ceiling must be omitted, not sent stale.
MAX_AGE_MS = {
    "facts": 1000,
    "pose": 1000,
    "gps": 1000,
    "battery": 5000,
    "task": 2000,
    "link": 5000,
}
# behavior.md B504: these facts must be null whenever the agent cannot vouch.
UNKNOWN_WHEN_DISCONNECTED = (
    "armed", "in_air", "landed", "armable", "failsafe", "mode",
    "relative_altitude_m", "flight_phase",
)
SUCCESS_ONLY_CODES = frozenset(("ACCEPTED", "ALREADY_SATISFIED"))

_UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$")
_DRONE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
# v2.1 vendor namespace (must match message.schema.json exactly).
_X_ACTION = re.compile(r"^x-[a-z0-9][a-z0-9._-]{0,31}$")
_X_EVENT_CODE = re.compile(r"^x-[A-Z0-9][A-Z0-9_]{0,61}$")
_X_REPORT_GROUP = re.compile(r"^x-[a-z0-9][a-z0-9._-]{0,31}$")
FLIGHT_PHASES = ("ground", "taking_off", "airborne", "landing", None)


def is_x_action(value) -> bool:
    return isinstance(value, str) and bool(_X_ACTION.match(value))


def is_x_event_code(value) -> bool:
    return isinstance(value, str) and bool(_X_EVENT_CODE.match(value))


def is_x_report_group(value) -> bool:
    return isinstance(value, str) and bool(_X_REPORT_GROUP.match(value))


class ContractError(ValueError):
    """Base class; ``layer`` tells the caller which check rejected the message."""

    layer = "?"


class WireError(ContractError):
    layer = "wire"


class SchemaError(ContractError):
    layer = "schema"


class SemanticError(ContractError):
    layer = "semantics"


# --------------------------------------------------------------------- typing


def _schema(message):
    raise SchemaError(message)


def _check_object(value, where):
    if not isinstance(value, dict):
        _schema("%s must be an object" % where)
    return value


def _check_array(value, where):
    if not isinstance(value, list):
        _schema("%s must be an array" % where)
    return value


def _check_string(value, where, minimum=0, maximum=None):
    if not isinstance(value, str):
        _schema("%s must be a string" % where)
    if len(value) < minimum:
        _schema("%s must be at least %d characters" % (where, minimum))
    if maximum is not None and len(value) > maximum:
        _schema("%s must be at most %d characters" % (where, maximum))
    return value


def _check_boolean(value, where):
    if not isinstance(value, bool):
        _schema("%s must be a boolean" % where)
    return value


def _check_number(value, where, minimum=None, maximum=None,
                  exclusive_minimum=None, exclusive_maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _schema("%s must be a number" % where)
    if not math.isfinite(value):
        _schema("%s must be finite" % where)
    if minimum is not None and value < minimum:
        _schema("%s must be >= %s" % (where, minimum))
    if maximum is not None and value > maximum:
        _schema("%s must be <= %s" % (where, maximum))
    if exclusive_minimum is not None and value <= exclusive_minimum:
        _schema("%s must be > %s" % (where, exclusive_minimum))
    if exclusive_maximum is not None and value >= exclusive_maximum:
        _schema("%s must be < %s" % (where, exclusive_maximum))
    return value


def _check_integer(value, where, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        _schema("%s must be an integer" % where)
    if minimum is not None and value < minimum:
        _schema("%s must be >= %s" % (where, minimum))
    if maximum is not None and value > maximum:
        _schema("%s must be <= %s" % (where, maximum))
    return value


def _check_enum(value, allowed, where):
    if value not in allowed:
        _schema("%s must be one of %s"
                % (where, ", ".join(str(item) for item in allowed)))
    return value


def _check_uuid(value, where):
    if not isinstance(value, str) or not _UUID4.match(value):
        _schema("%s must be a lowercase uuid4" % where)
    return value


def _check_request_id(value, where):
    if not isinstance(value, str) or not _REQUEST_ID.match(value):
        _schema("%s must match [A-Za-z0-9][A-Za-z0-9._-]{0,47}" % where)
    return value


def _check_optional(data, key, checker, where, *args):
    """Run ``checker`` on ``data[key]`` only when the key is present."""
    if key in data:
        checker(data[key], "%s.%s" % (where, key), *args)


def _require(data, keys, where):
    for key in keys:
        if key not in data:
            _schema("%s.%s is required" % (where, key))


def _nullable(value, checker, where, *args):
    if value is None:
        return None
    return checker(value, where, *args)


# ------------------------------------------------------------------- messages


def _check_altitude_span(value, where):
    """``{min, max}`` relative-altitude envelope, shared by takeoff and goto."""
    span = _check_object(value, where)
    _require(span, ("min", "max"), where)
    _check_number(span["min"], where + ".min", 0.1, 120)
    _check_number(span["max"], where + ".max", 0.1, 120)
    return span


def _check_hello(data):
    _check_object(data, "data")
    _require(data, ("role", "vehicle", "hostname", "capabilities", "reports",
                    "events", "timing"), "hello")
    _check_enum(data["role"], ("vehicle_agent",), "hello.role")

    vehicle = _check_object(data["vehicle"], "hello.vehicle")
    _require(vehicle, ("model", "firmware"), "hello.vehicle")
    _check_string(vehicle["model"], "hello.vehicle.model", 1, 32)
    _check_string(vehicle["firmware"], "hello.vehicle.firmware", 1, 32)
    _check_optional(vehicle, "serial", _check_string, "hello.vehicle", 1, 32)

    _check_string(data["hostname"], "hello.hostname", 1, 64)

    capabilities = _check_object(data["capabilities"], "hello.capabilities")
    if not capabilities:
        _schema("hello.capabilities must not be empty")
    for key, value in capabilities.items():
        if key.startswith("x-"):
            continue
        if key not in ACTIONS:
            _schema("hello.capabilities.%s is not a core action; use x- prefix" % key)
        where = "hello.capabilities." + key
        if key in ("arm", "disarm", "land", "abort"):
            _check_object(value, where)
            # v2.1 (B418): optional per-action result deadline.
            _check_optional(value, "timeout_ms", _check_integer, where, 1000, 120000)
        elif key == "takeoff":
            _check_object(value, where)
            _require(value, ("relative_altitude_m",), where)
            _check_altitude_span(value["relative_altitude_m"],
                                 where + ".relative_altitude_m")
            _check_optional(value, "timeout_ms", _check_integer, where, 1000, 120000)
        elif key == "velocity":
            _check_object(value, where)
            _require(value, ("max_forward_m_s", "max_right_m_s", "max_up_m_s",
                             "max_yaw_rate_deg_s"), where)
            for axis in ("max_forward_m_s", "max_right_m_s", "max_up_m_s"):
                _check_number(value[axis], where + "." + axis, exclusive_minimum=0, maximum=30)
            _check_number(value["max_yaw_rate_deg_s"], where + ".max_yaw_rate_deg_s",
                          exclusive_minimum=0, maximum=360)
            _check_optional(value, "timeout_ms", _check_integer, where, 1000, 120000)
        elif key == "goto":
            _check_object(value, where)
            _require(value, ("frames", "max_distance_m", "max_speed_m_s",
                             "acceptance_radius_m"), where)
            frames = _check_array(value["frames"], where + ".frames")
            if not frames:
                _schema(where + ".frames must not be empty")
            for frame in frames:
                _check_enum(frame, FRAMES, where + ".frames[]")
            if len(set(frames)) != len(frames):
                _schema(where + ".frames must be unique")
            _check_number(value["max_distance_m"], where + ".max_distance_m",
                          exclusive_minimum=0, maximum=100000)
            _check_number(value["max_speed_m_s"], where + ".max_speed_m_s",
                          exclusive_minimum=0, maximum=50)
            _check_number(value["acceptance_radius_m"], where + ".acceptance_radius_m",
                          exclusive_minimum=0, maximum=100)
            # v2.1: optional target-altitude envelope for goto.
            _check_optional(value, "relative_altitude_m", _check_altitude_span, where)
    if "abort" not in capabilities:
        _schema("hello.capabilities.abort is required")

    reports = _check_array(data["reports"], "hello.reports")
    if len(reports) < 2:
        _schema("hello.reports must list at least two groups")
    for group in reports:
        if group in REPORTS:
            continue
        if isinstance(group, str) and _X_REPORT_GROUP.match(group):
            continue
        _schema("hello.reports[] must be a core group or match %s"
                % _X_REPORT_GROUP.pattern)
    if len(set(reports)) != len(reports):
        _schema("hello.reports must be unique")

    _check_boolean(data["events"], "hello.events")

    timing = _check_object(data["timing"], "hello.timing")
    _require(timing, ("window_ms", "window_period_ms", "lease_ttl_ms"), "hello.timing")
    _check_integer(timing["window_ms"], "hello.timing.window_ms", 100, 1000)
    _check_integer(timing["window_period_ms"], "hello.timing.window_period_ms", 20, 500)
    _check_integer(timing["lease_ttl_ms"], "hello.timing.lease_ttl_ms", 500, 10000)


def _check_bye(data):
    _check_object(data, "data")
    _require(data, ("reason",), "bye")
    _check_enum(data["reason"], BYE_REASONS, "bye.reason")


def _check_window(data):
    _check_object(data, "data")
    _require(data, ("window_id", "valid_for_ms"), "window")
    _check_uuid(data["window_id"], "window.window_id")
    _check_integer(data["valid_for_ms"], "window.valid_for_ms", 100, 1000)


def _check_heartbeat(data):
    _check_object(data, "data")
    _require(data, ("target_session_id", "window_id", "lease_id"), "heartbeat")
    _check_uuid(data["target_session_id"], "heartbeat.target_session_id")
    _nullable(data["window_id"], _check_uuid, "heartbeat.window_id")
    _nullable(data["lease_id"], _check_uuid, "heartbeat.lease_id")


def _check_authority(data):
    _check_object(data, "data")
    _require(data, ("target_session_id", "id", "op", "window_id", "lease_id"), "authority")
    _check_uuid(data["target_session_id"], "authority.target_session_id")
    _check_request_id(data["id"], "authority.id")
    _check_uuid(data["window_id"], "authority.window_id")
    _check_uuid(data["lease_id"], "authority.lease_id")
    op = _check_enum(data["op"], ("grant", "revoke"), "authority.op")
    if op == "grant":
        _require(data, ("operator_id", "lease_ttl_ms"), "authority[grant]")
        _check_string(data["operator_id"], "authority.operator_id", 1, 64)
        _check_integer(data["lease_ttl_ms"], "authority.lease_ttl_ms", 500, 10000)
    else:
        for forbidden in ("operator_id", "lease_ttl_ms"):
            if forbidden in data:
                _schema("authority[revoke] must not carry %s" % forbidden)


def _check_position(value, where):
    position = _check_object(value, where)
    _require(position, ("frame",), where)
    frame = _check_enum(position["frame"], FRAMES, where + ".frame")
    if frame == "wgs84":
        _require(position, ("latitude_deg", "longitude_deg"), where)
        _check_number(position["latitude_deg"], where + ".latitude_deg", -90, 90)
        _check_number(position["longitude_deg"], where + ".longitude_deg", -180, 180)
        _check_optional(position, "relative_altitude_m", _check_number, where, 0.1, 120)
    else:
        _require(position, ("east_m", "north_m", "up_m"), where)
        for axis in ("east_m", "north_m", "up_m"):
            _check_number(position[axis], where + "." + axis)


def _check_params(action, params, where):
    _check_object(params, where)
    if action in ("arm", "disarm", "land", "abort"):
        if params:
            _schema("%s.params must be empty for %s" % (where, action))
    elif action == "takeoff":
        _require(params, ("relative_altitude_m",), where + ".params")
        _check_number(params["relative_altitude_m"],
                      where + ".params.relative_altitude_m", 0.1, 120)
    elif action == "velocity":
        _require(params, ("op",), where + ".params")
        _check_enum(params["op"], ("start", "stop"), where + ".params.op")
    elif action == "goto":
        _require(params, ("position",), where + ".params")
        _check_position(params["position"], where + ".params.position")
        _check_optional(params, "speed_m_s", _check_number,
                        where + ".params", None, 50, 0)
        _check_optional(params, "yaw_deg", _check_number,
                        where + ".params", 0, None, None, 360)


def _check_command(data):
    _check_object(data, "data")
    _require(data, ("target_session_id", "id", "kind", "action", "params",
                    "window_id", "lease_id"), "command")
    _check_uuid(data["target_session_id"], "command.target_session_id")
    _check_request_id(data["id"], "command.id")
    _check_uuid(data["window_id"], "command.window_id")
    _check_uuid(data["lease_id"], "command.lease_id")
    kind = _check_enum(data["kind"], ("discrete", "task"), "command.kind")
    action = data["action"]
    if action in ACTIONS:
        _check_params(action, data["params"], "command")
        expected = "task" if action == "goto" else "discrete"
        if kind != expected:
            _schema("command.kind must be %r for action %r" % (expected, action))
    elif is_x_action(action):
        # v2.1: vendor actions carry arbitrary params and either kind; the
        # capability declaration decides what they mean.
        _check_object(data["params"], "command.params")
    else:
        _schema("command.action must be a core action or match %s"
                % _X_ACTION.pattern)


def _check_ack(data):
    _check_object(data, "data")
    _require(data, ("id",), "ack")
    _check_request_id(data["id"], "ack.id")


def _check_result(data):
    _check_object(data, "data")
    _require(data, ("id", "status", "code", "message"), "result")
    _check_request_id(data["id"], "result.id")
    status = _check_enum(data["status"], STATUSES, "result.status")
    code = _check_enum(data["code"], CODES, "result.code")
    _check_string(data["message"], "result.message", 0, 160)
    _check_optional(data, "elapsed_ms", _check_integer, "result", 0, MAX_TIMESTAMP)
    canonical = {
        "success": "ACCEPTED",
        "already_satisfied": "ALREADY_SATISFIED",
        "cancelled": "TASK_PREEMPTED",
        "unknown": "RESULT_UNKNOWN",
    }
    if status in canonical and code != canonical[status]:
        _schema("result.status %r requires code %r" % (status, canonical[status]))


def _check_velocity(data):
    _check_object(data, "data")
    _require(data, ("target_session_id", "window_id", "lease_id", "forward_m_s",
                    "right_m_s", "up_m_s", "yaw_rate_deg_s"), "velocity")
    _check_uuid(data["target_session_id"], "velocity.target_session_id")
    _check_uuid(data["window_id"], "velocity.window_id")
    _check_uuid(data["lease_id"], "velocity.lease_id")
    for axis in ("forward_m_s", "right_m_s", "up_m_s"):
        _check_number(data[axis], "velocity." + axis, exclusive_minimum=-30, exclusive_maximum=30)
    _check_number(data["yaw_rate_deg_s"], "velocity.yaw_rate_deg_s",
                  exclusive_minimum=-360, exclusive_maximum=360)


def _check_age(data, where):
    _require(data, ("age_ms",), where)
    _check_integer(data["age_ms"], where + ".age_ms", 0, MAX_TIMESTAMP)


def _check_facts(data):
    where = "state.facts"
    _check_object(data, where)
    _check_age(data, where)
    _require(data, ("connected", "armed", "in_air", "landed", "armable",
                    "failsafe", "mode", "relative_altitude_m", "control"), where)
    _check_boolean(data["connected"], where + ".connected")
    for key in ("armed", "in_air", "landed", "armable", "failsafe"):
        _nullable(data[key], _check_boolean, where + "." + key)
    _nullable(data["mode"], _check_string, where + ".mode", 1, 64)
    _nullable(data["relative_altitude_m"], _check_number, where + ".relative_altitude_m")
    if "flight_phase" in data:
        # v2.1: four-state landing detection straight from the autopilot.
        _check_enum(data["flight_phase"], FLIGHT_PHASES, where + ".flight_phase")
    control = _check_object(data["control"], where + ".control")
    _require(control, ("active", "ready"), where + ".control")
    _check_boolean(control["active"], where + ".control.active")
    _check_boolean(control["ready"], where + ".control.ready")
    if data["in_air"] is True and data["landed"] is True:
        _schema(where + ".in_air and .landed must not both be true")


def _check_enu(value, where):
    vector = _check_object(value, where)
    _require(vector, ("east", "north", "up"), where)
    for axis in ("east", "north", "up"):
        _check_number(vector[axis], where + "." + axis)


def _check_pose(data):
    where = "state.pose"
    _check_object(data, where)
    _check_age(data, where)
    _require(data, ("heading_deg", "position_enu_m", "velocity_enu_m_s"), where)
    if data["heading_deg"] is not None:
        _check_number(data["heading_deg"], where + ".heading_deg",
                      0, None, None, 360)
    _nullable(data["position_enu_m"], _check_enu, where + ".position_enu_m")
    _nullable(data["velocity_enu_m_s"], _check_enu, where + ".velocity_enu_m_s")
    _nullable(data.get("roll_deg"), _check_number, where + ".roll_deg", -180, 180)
    _nullable(data.get("pitch_deg"), _check_number, where + ".pitch_deg", -90, 90)


def _check_battery(data):
    where = "state.battery"
    _check_object(data, where)
    _check_age(data, where)
    _require(data, ("remaining_percent", "voltage_v", "current_a"), where)
    _nullable(data["remaining_percent"], _check_number, where + ".remaining_percent", 0, 100)
    _nullable(data["voltage_v"], _check_number, where + ".voltage_v", 0, 1000)
    _nullable(data["current_a"], _check_number, where + ".current_a", -1000, 1000)
    _nullable(data.get("temperature_c"), _check_number, where + ".temperature_c", -60, 150)
    if not any(isinstance(data[key], (int, float)) and not isinstance(data[key], bool)
               for key in ("remaining_percent", "voltage_v", "current_a")):
        _schema(where + " must carry at least one measured value")


def _check_gps(data):
    where = "state.gps"
    _check_object(data, where)
    _check_age(data, where)
    _require(data, ("latitude_deg", "longitude_deg", "absolute_altitude_m",
                    "fix_type"), where)
    _check_number(data["latitude_deg"], where + ".latitude_deg", -90, 90)
    _check_number(data["longitude_deg"], where + ".longitude_deg", -180, 180)
    _check_number(data["absolute_altitude_m"], where + ".absolute_altitude_m", -500, 20000)
    _check_integer(data["fix_type"], where + ".fix_type", 0, 6)
    _check_optional(data, "satellites", _check_integer, where, 0, 64)
    _check_optional(data, "hdop", _check_number, where, 0, 50)


def _check_home(data):
    where = "state.home"
    _check_object(data, where)
    _require(data, ("age_ms", "latitude_deg", "longitude_deg", "altitude_m"), where)
    if data["age_ms"] is not None:
        _schema(where + ".age_ms must be null: home is a static reference")
    _check_number(data["latitude_deg"], where + ".latitude_deg", -90, 90)
    _check_number(data["longitude_deg"], where + ".longitude_deg", -180, 180)
    _check_number(data["altitude_m"], where + ".altitude_m", -500, 20000)


def _check_task(data):
    where = "state.task"
    _check_object(data, where)
    _check_age(data, where)
    _require(data, ("id", "action", "phase", "percent", "started_at_ms"), where)
    _check_request_id(data["id"], where + ".id")
    action = data["action"]
    if action != "goto" and not is_x_action(action):
        _schema(where + ".action must be 'goto' or match %s" % _X_ACTION.pattern)
    _check_enum(data["phase"], PHASES, where + ".phase")
    _check_number(data["percent"], where + ".percent", 0, 100)
    _check_integer(data["started_at_ms"], where + ".started_at_ms", 0, MAX_TIMESTAMP)


def _check_link(data):
    where = "state.link"
    _check_object(data, where)
    _check_age(data, where)
    _nullable(data.get("rssi_dbm"), _check_number, where + ".rssi_dbm", -150, 0)
    _nullable(data.get("latency_ms"), _check_number, where + ".latency_ms", 0, 60000)
    _nullable(data.get("loss_percent"), _check_number, where + ".loss_percent", 0, 100)


def _check_state(data):
    _check_object(data, "data")
    _require(data, ("facts", "pose"), "state")
    _check_facts(data["facts"])
    _check_pose(data["pose"])
    for group, checker in (("battery", _check_battery), ("gps", _check_gps),
                           ("home", _check_home), ("task", _check_task),
                           ("link", _check_link)):
        if group in data:
            checker(data[group])


def _check_event(data):
    _check_object(data, "data")
    _require(data, ("id", "code", "severity", "at_ms"), "event")
    _check_request_id(data["id"], "event.id")
    code = data["code"]
    if code not in EVENT_CODES and not is_x_event_code(code):
        _schema("event.code must be a core code or match %s"
                % _X_EVENT_CODE.pattern)
    _check_enum(data["severity"], SEVERITIES, "event.severity")
    _check_integer(data["at_ms"], "event.at_ms", 0, MAX_TIMESTAMP)
    _check_optional(data, "task_id", _check_request_id, "event")
    _check_optional(data, "detail", _check_object, "event")


def _check_error(data):
    _check_object(data, "data")
    _require(data, ("code", "message"), "error")
    _check_enum(data["code"], CODES, "error.code")
    _check_string(data["message"], "error.message", 0, 160)
    _check_optional(data, "request_id", _check_request_id, "error")


_DATA_CHECKERS = {
    "hello": _check_hello,
    "bye": _check_bye,
    "window": _check_window,
    "heartbeat": _check_heartbeat,
    "authority": _check_authority,
    "command": _check_command,
    "ack": _check_ack,
    "result": _check_result,
    "velocity": _check_velocity,
    "state": _check_state,
    "event": _check_event,
    "error": _check_error,
}


# --------------------------------------------------------------------- layers


def check_schema(message):
    """Layer 2: envelope and per-type structure. Raises ``SchemaError``."""
    if not isinstance(message, dict):
        _schema("top level must be an object")
    _require(message, ENVELOPE_FIELDS, "envelope")
    if not isinstance(message["version"], int) or isinstance(message["version"], bool) \
            or message["version"] != WIRE_VERSION:
        _schema("envelope.version must be the integer %d" % WIRE_VERSION)
    kind = _check_enum(message["type"], MESSAGE_TYPES, "envelope.type")
    if not isinstance(message["drone_id"], str) or not _DRONE_ID.match(message["drone_id"]):
        _schema("envelope.drone_id must match [a-z0-9][a-z0-9._-]{0,63}")
    _check_uuid(message["session_id"], "envelope.session_id")
    _check_integer(message["sequence"], "envelope.sequence", 1, MAX_SEQUENCE)
    _check_integer(message["timestamp_ms"], "envelope.timestamp_ms", 0, MAX_TIMESTAMP)
    _check_object(message["data"], "envelope.data")
    _DATA_CHECKERS[kind](message["data"])
    return message


def check_semantics(message):
    """Layer 3: stateless cross-field rules. Raises ``SemanticError``."""
    kind, data = message["type"], message["data"]

    if kind == "hello":
        reports = data["reports"]
        for required in ("facts", "pose"):
            if required not in reports:
                raise SemanticError("hello.reports must declare %r" % required)
        timing = data["timing"]
        if timing["window_period_ms"] >= timing["window_ms"]:
            raise SemanticError(
                "hello.timing.window_period_ms must be less than window_ms")
        takeoff = data["capabilities"].get("takeoff")
        if takeoff is not None:
            span = takeoff["relative_altitude_m"]
            if span["min"] >= span["max"]:
                raise SemanticError(
                    "takeoff.relative_altitude_m min must be below max")
        goto = data["capabilities"].get("goto")
        if goto is not None:
            if goto["acceptance_radius_m"] >= goto["max_distance_m"]:
                raise SemanticError(
                    "goto.acceptance_radius_m must be below max_distance_m")
            span = goto.get("relative_altitude_m")
            if span is not None and span["min"] >= span["max"]:
                raise SemanticError(
                    "goto.relative_altitude_m min must be below max")

    elif kind == "state":
        for group, ceiling in MAX_AGE_MS.items():
            block = data.get(group)
            if block is None:
                continue
            if block["age_ms"] > ceiling:
                raise SemanticError("state.%s.age_ms is %d, ceiling is %d"
                                    % (group, block["age_ms"], ceiling))
        facts = data["facts"]
        if facts["connected"] is False:
            asserted = [key for key in UNKNOWN_WHEN_DISCONNECTED
                        if facts.get(key) is not None]
            if asserted:
                raise SemanticError(
                    "disconnected agent asserts unknown facts: %s"
                    % ", ".join(asserted))
            if facts["control"]["active"] or facts["control"]["ready"]:
                raise SemanticError("disconnected agent claims control readiness")
        elif facts["control"]["active"] and not facts["control"]["ready"]:
            raise SemanticError("control.active requires control.ready")
        phase = facts.get("flight_phase")
        if phase == "ground" and facts["in_air"] is True:
            raise SemanticError("flight_phase ground contradicts in_air true")
        if phase == "airborne" and facts["landed"] is True:
            raise SemanticError("flight_phase airborne contradicts landed true")
        task = data.get("task")
        if task is not None and task["percent"] >= 100 and task["phase"] != "finishing":
            raise SemanticError("task at 100 percent must be in the finishing phase")

    elif kind == "result":
        if data["status"] in ("rejected", "failed", "cancelled"):
            if data["code"] in SUCCESS_ONLY_CODES:
                raise SemanticError("result status %r cannot carry code %r"
                                    % (data["status"], data["code"]))

    elif kind == "error":
        if data["code"] in SUCCESS_ONLY_CODES:
            raise SemanticError("error cannot carry success code %r" % data["code"])

    return message


# -------------------------------------------------------------- wire encoding


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key: %r" % key)
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("non-finite number: %s" % value)


def _walk(value, depth=0):
    if isinstance(value, (dict, list)):
        if depth + 1 > MAX_DEPTH:
            raise ValueError("nesting deeper than %d" % MAX_DEPTH)
        for child in value.values() if isinstance(value, dict) else value:
            _walk(child, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite number")


def decode(raw):
    """Layer 1: bytes -> dict. Raises ``WireError``."""
    if not raw:
        raise WireError("empty datagram")
    if len(raw) > MAX_BYTES:
        raise WireError("datagram is %d bytes, limit is %d" % (len(raw), MAX_BYTES))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WireError("invalid utf-8: %s" % exc)
    try:
        message = json.loads(text, object_pairs_hook=_unique_object,
                             parse_constant=_reject_constant)
    except ValueError as exc:
        raise WireError("invalid json: %s" % exc)
    if not isinstance(message, dict):
        raise WireError("top level JSON value is not an object")
    try:
        _walk(message)
    except (ValueError, RecursionError) as exc:
        raise WireError(str(exc))
    return message


def encode(message):
    """dict -> bytes, refusing anything that would not survive the wire."""
    raw = json.dumps(message, ensure_ascii=False, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise WireError("datagram would be %d bytes, limit is %d" % (len(raw), MAX_BYTES))
    return raw


def validate(raw):
    """All three layers. Raises the layer-specific error; returns the message."""
    message = decode(raw)
    check_schema(message)
    check_semantics(message)
    return message


def classify(raw):
    """Return ``(ok, layer, reason, message)`` without raising."""
    try:
        return True, None, "", validate(raw)
    except ContractError as exc:
        return False, exc.layer, str(exc), None


# ------------------------------------------------------------------- builders


def new_session_id():
    return str(uuid.uuid4())


def new_uuid():
    return str(uuid.uuid4())


def new_request_id(prefix):
    return "%s-%s" % (prefix, uuid.uuid4().hex[:8])


def build(kind, drone_id, session_id, sequence, timestamp_ms, data):
    return {
        "version": WIRE_VERSION,
        "type": kind,
        "drone_id": drone_id,
        "session_id": session_id,
        "sequence": sequence,
        "timestamp_ms": int(timestamp_ms),
        "data": data,
    }


def result_data(request_id, status, code, message, elapsed_ms=None):
    data = {"id": request_id, "status": status, "code": code, "message": message}
    if elapsed_ms is not None:
        data["elapsed_ms"] = int(elapsed_ms)
    return data


def error_data(code, message, request_id=None):
    data = {"code": code, "message": message}
    if request_id is not None:
        data["request_id"] = request_id
    return data
