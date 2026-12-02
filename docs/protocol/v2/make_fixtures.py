#!/usr/bin/env python3
"""Generate fixtures.json for UDP Control Protocol v2.1.

Run: python3 docs/protocol/v2/make_fixtures.py
Then: python3 docs/protocol/v2/validate.py

Every case declares the layer it must die at, so a receiver that rejects a
message for the wrong reason does not silently pass:

  wire      datagram framing (size, utf-8, json, depth, duplicate keys)
  schema    structure and enum membership
  semantics cross-field rules JSON Schema cannot express

The enum lists below are hard-coded on purpose: if the schema grows a code or
an action and this file is not updated, validate.py's coverage check fails.
"""
import copy
import json
from pathlib import Path

OUT = Path(__file__).resolve().parent / "fixtures.json"

DRONE = "sim-drone-01"
AGENT_SESSION = "0d6f8f0e-6a1f-4a3e-8f7e-2f6f0b9a1c33"
HUB_SESSION = "5a2e4c1d-7b3f-4a2c-9d1e-6f0a2b4c8d11"
WINDOW = "7b1c9d2e-3f4a-4b5c-8d6e-9f0a1b2c3d4e"
LEASE = "91ab3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
TS = 1796129000123

CODES = [
    "ACCEPTED",
    "ALREADY_SATISFIED",
    "UNSUPPORTED_VERSION",
    "UNSUPPORTED_MESSAGE",
    "UNSUPPORTED_ACTION",
    "BAD_MESSAGE",
    "OUT_OF_RANGE",
    "TARGET_MISMATCH",
    "SESSION_MISMATCH",
    "LEASE_BUSY",
    "LEASE_NOT_HELD",
    "LEASE_INVALID",
    "WINDOW_EXPIRED",
    "REQUEST_CONFLICT",
    "NOT_CONNECTED",
    "STATE_UNAVAILABLE",
    "NOT_ARMABLE",
    "NOT_ARMED",
    "NOT_AIRBORNE",
    "ALREADY_AIRBORNE",
    "NOT_LANDED",
    "CONTROL_NOT_READY",
    "CONTROL_INACTIVE",
    "LANDING_IN_PROGRESS",
    "BUSY",
    "RESOURCE_EXHAUSTED",
    "SERVICE_UNAVAILABLE",
    "EXECUTION_FAILED",
    "RESULT_UNKNOWN",
    "TASK_PREEMPTED",
    "TASK_TIMEOUT",
]

EVENT_CODES = [
    "HELLO_ACCEPTED",
    "LINK_LOST",
    "LINK_RESTORED",
    "AUTHORITY_GRANTED",
    "AUTHORITY_LOST",
    "ARMED",
    "DISARMED",
    "TAKEOFF_STARTED",
    "TAKEOFF_COMPLETED",
    "LANDING_STARTED",
    "LANDING_COMPLETED",
    "TASK_STARTED",
    "TASK_ARRIVED",
    "TASK_FAILED",
    "TASK_CANCELLED",
    "LOW_BATTERY",
    "FAILSAFE_ENGAGED",
    "FAILSAFE_CLEARED",
    "GPS_DEGRADED",
    "GPS_RESTORED",
    "CONTROL_OVERRUN",
]


def envelope(kind, data, session=AGENT_SESSION, sequence=1):
    return {
        "version": 2,
        "type": kind,
        "drone_id": DRONE,
        "session_id": session,
        "sequence": sequence,
        "timestamp_ms": TS,
        "data": data,
    }


def agent(kind, data, sequence=1):
    return envelope(kind, data, AGENT_SESSION, sequence)


def hub(kind, data, sequence=1):
    return envelope(kind, data, HUB_SESSION, sequence)


CAPS_FULL = {
    "arm": {},
    "disarm": {},
    "takeoff": {"relative_altitude_m": {"min": 0.5, "max": 20.0}},
    "land": {},
    "velocity": {
        "max_forward_m_s": 3.0,
        "max_right_m_s": 3.0,
        "max_up_m_s": 1.0,
        "max_yaw_rate_deg_s": 90.0,
    },
    "goto": {
        "frames": ["wgs84"],
        "max_distance_m": 500.0,
        "max_speed_m_s": 5.0,
        "acceptance_radius_m": 1.0,
    },
    "abort": {},
}

HELLO = agent(
    "hello",
    {
        "role": "vehicle_agent",
        "vehicle": {"model": "SimUAV", "firmware": "sim-2.0.0", "serial": "SIM-0001"},
        "hostname": "sim-uav-01",
        "capabilities": CAPS_FULL,
        "reports": ["facts", "pose", "battery", "gps", "home"],
        "events": True,
        "timing": {"window_ms": 300, "window_period_ms": 100, "lease_ttl_ms": 3000},
    },
)

HELLO_MIN = agent(
    "hello",
    {
        "role": "vehicle_agent",
        "vehicle": {"model": "BenchNode", "firmware": "2.0.0"},
        "hostname": "bench-node-01",
        "capabilities": {"abort": {}},
        "reports": ["facts", "pose"],
        "events": False,
        "timing": {"window_ms": 1000, "window_period_ms": 500, "lease_ttl_ms": 10000},
    },
)

WINDOW_MSG = agent("window", {"window_id": WINDOW, "valid_for_ms": 300}, 12)

HEARTBEAT = hub(
    "heartbeat", {"target_session_id": AGENT_SESSION, "window_id": WINDOW, "lease_id": LEASE}
)

AUTHORITY_GRANT = hub(
    "authority",
    {
        "target_session_id": AGENT_SESSION,
        "id": "a-7",
        "op": "grant",
        "operator_id": "web-alice",
        "lease_id": LEASE,
        "lease_ttl_ms": 3000,
        "window_id": WINDOW,
    },
)

AUTHORITY_REVOKE = hub(
    "authority",
    {
        "target_session_id": AGENT_SESSION,
        "id": "a-8",
        "op": "revoke",
        "lease_id": LEASE,
        "window_id": WINDOW,
    },
)


def command(cid, action, params, kind):
    return hub(
        "command",
        {
            "target_session_id": AGENT_SESSION,
            "id": cid,
            "kind": kind,
            "action": action,
            "params": params,
            "window_id": WINDOW,
            "lease_id": LEASE,
        },
        sequence=42,
    )


CMD_ARM = command("c-0001", "arm", {}, "discrete")
CMD_TAKEOFF = command("c-0002", "takeoff", {"relative_altitude_m": 2.0}, "discrete")
CMD_VELOCITY_START = command("c-0003", "velocity", {"op": "start"}, "discrete")
CMD_ABORT = command("c-0004", "abort", {}, "discrete")
CMD_GOTO_WGS84 = command(
    "c-0005",
    "goto",
    {
        "position": {
            "frame": "wgs84",
            "latitude_deg": 32.042,
            "longitude_deg": 118.782,
            "relative_altitude_m": 5.0,
        },
        "speed_m_s": 2.0,
    },
    "task",
)
CMD_GOTO_ENU = command(
    "c-0006", "goto", {"position": {"frame": "enu", "east_m": 40.0, "north_m": -10.0, "up_m": 5.0}}, "task"
)

ACK = agent("ack", {"id": "c-0002"}, 33)

RESULT_OK = agent(
    "result", {"id": "c-0002", "status": "success", "code": "ACCEPTED", "message": "at 2.0 m", "elapsed_ms": 4210}, 34
)

VELOCITY = hub(
    "velocity",
    {
        "target_session_id": AGENT_SESSION,
        "window_id": WINDOW,
        "lease_id": LEASE,
        "forward_m_s": 0.5,
        "right_m_s": 0.0,
        "up_m_s": 0.0,
        "yaw_rate_deg_s": 12.0,
    },
)

STATE_AIR = agent(
    "state",
    {
        "facts": {
            "age_ms": 0,
            "connected": True,
            "armed": True,
            "in_air": True,
            "landed": False,
            "armable": False,
            "failsafe": False,
            "mode": "OFFBOARD",
            "relative_altitude_m": 2.04,
            "control": {"active": True, "ready": True},
        },
        "pose": {
            "age_ms": 0,
            "heading_deg": 137.5,
            "position_enu_m": {"east": 0.4, "north": 0.9, "up": 2.04},
            "velocity_enu_m_s": {"east": 0.0, "north": 1.0, "up": 0.0},
            "roll_deg": 1.2,
            "pitch_deg": -0.8,
        },
        "battery": {
            "age_ms": 420,
            "remaining_percent": 99.2,
            "voltage_v": 16.7,
            "current_a": 3.4,
            "temperature_c": 31.0,
        },
        "gps": {
            "age_ms": 180,
            "latitude_deg": 32.041233,
            "longitude_deg": 118.781002,
            "absolute_altitude_m": 14.0,
            "fix_type": 3,
            "satellites": 14,
            "hdop": 0.8,
        },
        "home": {
            "age_ms": None,
            "latitude_deg": 32.040991,
            "longitude_deg": 118.780881,
            "altitude_m": 12.0,
        },
        "task": {
            "age_ms": 120,
            "id": "c-0005",
            "action": "goto",
            "phase": "executing",
            "percent": 62,
            "started_at_ms": 1796128994200,
        },
    },
    1287,
)

STATE_IDLE = agent(
    "state",
    {
        "facts": {
            "age_ms": 40,
            "connected": True,
            "armed": False,
            "in_air": False,
            "landed": True,
            "armable": True,
            "failsafe": False,
            "mode": "STABILIZED",
            "relative_altitude_m": 0.0,
            "control": {"active": False, "ready": False},
        },
        "pose": {
            "age_ms": 40,
            "heading_deg": 0.0,
            "position_enu_m": {"east": 0.0, "north": 0.0, "up": 0.0},
            "velocity_enu_m_s": {"east": 0.0, "north": 0.0, "up": 0.0},
        },
    },
    3,
)

STATE_LOST = agent(
    "state",
    {
        "facts": {
            "age_ms": 900,
            "connected": False,
            "armed": None,
            "in_air": None,
            "landed": None,
            "armable": None,
            "failsafe": None,
            "mode": None,
            "relative_altitude_m": None,
            "control": {"active": False, "ready": False},
        },
        "pose": {
            "age_ms": 900,
            "heading_deg": None,
            "position_enu_m": None,
            "velocity_enu_m_s": None,
        },
    },
    70,
)

EVENT = agent(
    "event",
    {
        "id": "e-17",
        "code": "TASK_ARRIVED",
        "severity": "info",
        "at_ms": 1796129000456,
        "task_id": "c-0005",
        "detail": {"distance_m": 0.4},
    },
    40,
)

ERROR = hub("error", {"code": "BAD_MESSAGE", "message": "unknown field type", "request_id": "c-0005"})

BYE = agent("bye", {"reason": "shutdown"}, 1400)

cases = []


def ok(case_id, message):
    cases.append({"id": case_id, "valid": True, "message": message})


def bad(case_id, base, layer, *ops):
    message = copy.deepcopy(base)
    for op in ops:
        apply(message, op)
    cases.append({"id": case_id, "valid": False, "layer": layer, "message": message})


def apply(message, op):
    kind, path = op[0], op[1]
    parts = path.split(".")
    node = message
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    leaf = parts[-1]
    if kind == "set":
        if isinstance(node, list):
            node[int(leaf)] = op[2]
        else:
            node[leaf] = op[2]
    elif kind == "del":
        if isinstance(node, list):
            del node[int(leaf)]
        else:
            del node[leaf]
    else:
        raise ValueError("unknown mutation %r" % (kind,))


def set_(path, value):
    return ("set", path, value)


def with_ops(base, *ops):
    """Return a mutated copy of ``base`` (for valid vectors that need a tweak)."""
    message = copy.deepcopy(base)
    for op in ops:
        apply(message, op)
    return message


def del_(path):
    return ("del", path)


# ---------------------------------------------------------------- valid cases

ok("hello_full", HELLO)
ok("hello_minimal", HELLO_MIN)
ok(
    "hello_x_extension_capability",
    agent(
        "hello",
        {
            "role": "vehicle_agent",
            "vehicle": {"model": "PX4", "firmware": "1.15.0"},
            "hostname": "px4-01",
            "capabilities": {"abort": {}, "x-dji-gimbal": {"pitch_range_deg": [-90, 30]}},
            "reports": ["facts", "pose", "gps", "link"],
            "events": True,
            "timing": {"window_ms": 500, "window_period_ms": 200, "lease_ttl_ms": 5000},
        },
    ),
)
ok("window_default", WINDOW_MSG)
ok("window_max_validity", agent("window", {"window_id": WINDOW, "valid_for_ms": 1000}, 13))
ok("heartbeat_holding_lease", HEARTBEAT)
ok("heartbeat_idle", hub("heartbeat", {"target_session_id": AGENT_SESSION, "window_id": WINDOW, "lease_id": None}))
ok("heartbeat_before_first_window", hub("heartbeat", {"target_session_id": AGENT_SESSION, "window_id": None, "lease_id": None}))
ok("authority_grant", AUTHORITY_GRANT)
ok("authority_revoke", AUTHORITY_REVOKE)
ok("command_arm", CMD_ARM)
ok("command_disarm", command("c-0007", "disarm", {}, "discrete"))
ok("command_takeoff", CMD_TAKEOFF)
ok("command_land", command("c-0008", "land", {}, "discrete"))
ok("command_velocity_start", CMD_VELOCITY_START)
ok("command_velocity_stop", command("c-0009", "velocity", {"op": "stop"}, "discrete"))
ok("command_abort", CMD_ABORT)
ok("command_goto_wgs84", CMD_GOTO_WGS84)
ok("command_goto_enu", CMD_GOTO_ENU)
ok(
    "command_goto_with_speed_and_yaw",
    command(
        "c-0010",
        "goto",
        {
            "position": {
                "frame": "wgs84",
                "latitude_deg": -33.8688,
                "longitude_deg": 151.2093,
                "relative_altitude_m": 30.0,
            },
            "speed_m_s": 4.5,
            "yaw_deg": 270.0,
        },
        "task",
    ),
)
ok("ack", ACK)
ok("ack_with_unknown_field", agent("ack", {"id": "c-0002", "x-note": "forward compatible"}, 35))
ok("result_success", RESULT_OK)
ok("result_already_satisfied", agent("result", {"id": "c-0001", "status": "already_satisfied", "code": "ALREADY_SATISFIED", "message": "already armed"}, 36))
ok("result_rejected", agent("result", {"id": "c-0011", "status": "rejected", "code": "BUSY", "message": "task c-0005 running"}, 37))
ok("result_failed", agent("result", {"id": "c-0012", "status": "failed", "code": "TASK_TIMEOUT", "message": "no progress for 30 s"}, 38))
ok("result_cancelled", agent("result", {"id": "c-0005", "status": "cancelled", "code": "TASK_PREEMPTED", "message": "preempted by c-0013"}, 39))
ok("result_unknown", agent("result", {"id": "c-0014", "status": "unknown", "code": "RESULT_UNKNOWN", "message": "link lost"}, 41))

RESULT_FOR_CODE = {
    "ACCEPTED": "success",
    "ALREADY_SATISFIED": "already_satisfied",
    "TASK_PREEMPTED": "cancelled",
    "RESULT_UNKNOWN": "unknown",
}
for code in CODES:
    status = RESULT_FOR_CODE.get(code, "failed")
    ok(
        "result_code_" + code.lower(),
        agent(
            "result",
            {"id": "c-9" + code[:6].lower(), "status": status, "code": code, "message": code.lower()},
            50,
        ),
    )

ok("velocity_hover", hub("velocity", {"target_session_id": AGENT_SESSION, "window_id": WINDOW, "lease_id": LEASE, "forward_m_s": 0.0, "right_m_s": 0.0, "up_m_s": 0.0, "yaw_rate_deg_s": 0.0}))
ok("velocity_forward_left_climb", hub("velocity", {"target_session_id": AGENT_SESSION, "window_id": WINDOW, "lease_id": LEASE, "forward_m_s": 1.2, "right_m_s": -0.3, "up_m_s": 0.4, "yaw_rate_deg_s": -30.0}))
ok("velocity_range_extremes", hub("velocity", {"target_session_id": AGENT_SESSION, "window_id": WINDOW, "lease_id": LEASE, "forward_m_s": -29.9, "right_m_s": 29.9, "up_m_s": -29.9, "yaw_rate_deg_s": 359.0}))

ok("state_airborne_full", STATE_AIR)
ok("state_idle_ground", STATE_IDLE)
ok(
    "state_indoor_no_position",
    agent(
        "state",
        {
            "facts": {
                "age_ms": 10,
                "connected": True,
                "armed": True,
                "in_air": True,
                "landed": False,
                "armable": False,
                "failsafe": False,
                "mode": "POSCTL",
                "relative_altitude_m": None,
                "control": {"active": False, "ready": False},
            },
            "pose": {
                "age_ms": 10,
                "heading_deg": 271.0,
                "position_enu_m": None,
                "velocity_enu_m_s": None,
            },
        },
        7,
    ),
)
ok(
    "state_disconnected",
    agent(
        "state",
        {
            "facts": {
                "age_ms": 900,
                "connected": False,
                "armed": None,
                "in_air": None,
                "landed": None,
                "armable": None,
                "failsafe": None,
                "mode": None,
                "relative_altitude_m": None,
                "control": {"active": False, "ready": False},
            },
            "pose": {"age_ms": 900, "heading_deg": None, "position_enu_m": None, "velocity_enu_m_s": None},
        },
        8,
    ),
)
ok(
    "state_with_link",
    agent(
        "state",
        {
            "facts": STATE_AIR["data"]["facts"],
            "pose": STATE_AIR["data"]["pose"],
            "link": {"age_ms": 250, "rssi_dbm": -61.5, "latency_ms": 38.0, "loss_percent": 0.4},
        },
        9,
    ),
)
ok(
    "state_task_starting",
    agent(
        "state",
        {
            "facts": STATE_AIR["data"]["facts"],
            "pose": STATE_AIR["data"]["pose"],
            "task": {"age_ms": 5, "id": "c-0016", "action": "goto", "phase": "starting", "percent": 0, "started_at_ms": 1796129000000},
        },
        10,
    ),
)
ok(
    "state_task_finishing",
    agent(
        "state",
        {
            "facts": STATE_AIR["data"]["facts"],
            "pose": STATE_AIR["data"]["pose"],
            "task": {"age_ms": 5, "id": "c-0017", "action": "goto", "phase": "finishing", "percent": 100, "started_at_ms": 1796128950000},
        },
        11,
    ),
)

for index, code in enumerate(EVENT_CODES):
    severity = "critical" if code in ("FAILSAFE_ENGAGED", "LOW_BATTERY") else "info"
    if code in ("GPS_DEGRADED", "CONTROL_OVERRUN", "LINK_LOST"):
        severity = "warning"
    ok(
        "event_code_" + code.lower(),
        agent("event", {"id": "e-%02d" % index, "code": code, "severity": severity, "at_ms": TS}, 60 + index),
    )
ok(
    "event_with_task_and_detail",
    agent(
        "event",
        {"id": "e-99", "code": "TASK_FAILED", "severity": "warning", "at_ms": TS, "task_id": "c-0005", "detail": {"code": "OUT_OF_RANGE", "distance_m": 812.0}},
        80,
    ),
)

ok("error_bad_message", ERROR)
ok("error_unsupported_version", hub("error", {"code": "UNSUPPORTED_VERSION", "message": "wire version 1 is not accepted"}))
ok("bye_shutdown", BYE)
for reason in ("restart", "fatal", "operator"):
    ok("bye_" + reason, agent("bye", {"reason": reason}, 1401))

# -------------------------------------------------------------- invalid cases

cases.append({"id": "wire_empty_datagram", "valid": False, "layer": "wire", "raw_hex": ""})
cases.append({"id": "wire_oversized_datagram", "valid": False, "layer": "wire", "raw_utf8": None})
cases[-1]["raw_utf8"] = json.dumps(
    {**ACK, "data": {**ACK["data"], "x-pad": "p" * 1300}}, separators=(",", ":")
)
cases.append({"id": "wire_invalid_utf8", "valid": False, "layer": "wire", "raw_hex": "7b2276657273696f6e223a32ff7d"})
cases.append({"id": "wire_duplicate_key", "valid": False, "layer": "wire",
              "raw_utf8": '{"version":2,"type":"ack","type":"bye","drone_id":"d","session_id":"%s","sequence":1,"timestamp_ms":1,"data":{"id":"c-1"}}' % AGENT_SESSION})
cases.append({"id": "wire_nan", "valid": False, "layer": "wire",
              "raw_utf8": '{"version":2,"type":"ack","drone_id":"d","session_id":"%s","sequence":1,"timestamp_ms":1,"data":{"id":NaN}}' % AGENT_SESSION})
cases.append({"id": "wire_infinity", "valid": False, "layer": "wire",
              "raw_utf8": '{"version":2,"type":"ack","drone_id":"d","session_id":"%s","sequence":1,"timestamp_ms":Infinity,"data":{"id":"c-1"}}' % AGENT_SESSION})
cases.append({"id": "wire_top_level_array", "valid": False, "layer": "wire", "raw_utf8": '[]'})
cases.append({"id": "wire_not_json", "valid": False, "layer": "wire", "raw_utf8": 'type=ack'})
cases.append({"id": "wire_deep_nesting", "valid": False, "layer": "wire",
              "raw_utf8": '{"version":2,"type":"ack","drone_id":"d","session_id":"%s","sequence":1,"timestamp_ms":1,"data":%s}'
              % (AGENT_SESSION, '{"a":' * 18 + "1" + "}" * 18)})

bad("env_version_1", ACK, "schema", set_("version", 1))
bad("env_version_3", ACK, "schema", set_("version", 3))
bad("env_version_string", ACK, "schema", set_("version", "2"))
bad("env_missing_type", ACK, "schema", del_("type"))
bad("env_unknown_type", ACK, "schema", set_("type", "status"))
bad("env_missing_drone_id", ACK, "schema", del_("drone_id"))
bad("env_drone_id_uppercase", ACK, "schema", set_("drone_id", "Sim-Drone"))
bad("env_drone_id_empty", ACK, "schema", set_("drone_id", ""))
bad("env_drone_id_too_long", ACK, "schema", set_("drone_id", "a" * 65))
bad("env_drone_id_leading_dash", ACK, "schema", set_("drone_id", "-drone"))
bad("env_session_id_not_uuid4", ACK, "schema", set_("session_id", "0d6f8f0e-6a1f-1a3e-8f7e-2f6f0b9a1c33"))
bad("env_session_id_uppercase", ACK, "schema", set_("session_id", AGENT_SESSION.upper()))
bad("env_sequence_zero", ACK, "schema", set_("sequence", 0))
bad("env_sequence_overflow", ACK, "schema", set_("sequence", 2147483648))
bad("env_sequence_float", ACK, "schema", set_("sequence", 1.5))
bad("env_timestamp_negative", ACK, "schema", set_("timestamp_ms", -1))
bad("env_data_not_object", ACK, "schema", set_("data", []))
bad("env_missing_data", ACK, "schema", del_("data"))

bad("hello_missing_capabilities", HELLO, "schema", del_("data.capabilities"))
bad("hello_empty_capabilities", HELLO, "schema", set_("data.capabilities", {}))
bad("hello_without_abort", HELLO, "schema", del_("data.capabilities.abort"))
bad("hello_unknown_capability", HELLO, "schema", set_("data.capabilities.hold", {}))
bad("hello_takeoff_without_limits", HELLO, "schema", set_("data.capabilities.takeoff", {}))
bad("hello_velocity_without_limit", HELLO, "schema", del_("data.capabilities.velocity.max_up_m_s"))
bad("hello_goto_empty_frames", HELLO, "schema", set_("data.capabilities.goto.frames", []))
bad("hello_goto_unknown_frame", HELLO, "schema", set_("data.capabilities.goto.frames", ["ned"]))
bad("hello_reports_duplicate", HELLO, "schema", set_("data.reports", ["facts", "pose", "pose"]))
bad("hello_reports_unknown_group", HELLO, "schema", set_("data.reports", ["facts", "pose", "camera"]))
bad("hello_events_not_boolean", HELLO, "schema", set_("data.events", "yes"))
bad("hello_vehicle_missing_firmware", HELLO, "schema", del_("data.vehicle.firmware"))
bad("hello_role_wrong", HELLO, "schema", set_("data.role", "control_hub"))
bad("hello_timing_missing_lease", HELLO, "schema", del_("data.timing.lease_ttl_ms"))
bad("hello_timing_too_short", HELLO, "schema", set_("data.timing.window_ms", 10))
bad("hello_takeoff_min_not_below_max", HELLO, "semantics", set_("data.capabilities.takeoff.relative_altitude_m.min", 20.0))
bad("hello_reports_without_pose", HELLO, "semantics", set_("data.reports", ["facts", "battery"]))
bad("hello_reports_without_facts", HELLO, "semantics", set_("data.reports", ["pose", "battery"]))
bad("hello_window_period_not_below_window", HELLO, "semantics", set_("data.timing.window_period_ms", 300))
bad("hello_goto_radius_not_below_distance", HELLO, "semantics", set_("data.capabilities.goto.acceptance_radius_m", 100.0), set_("data.capabilities.goto.max_distance_m", 50.0))

bad("window_validity_too_short", WINDOW_MSG, "schema", set_("data.valid_for_ms", 99))
bad("window_validity_too_long", WINDOW_MSG, "schema", set_("data.valid_for_ms", 1001))
bad("window_id_not_uuid", WINDOW_MSG, "schema", set_("data.window_id", "window-1"))
bad("window_missing_id", WINDOW_MSG, "schema", del_("data.window_id"))

bad("heartbeat_missing_lease_field", HEARTBEAT, "schema", del_("data.lease_id"))
bad("heartbeat_target_not_uuid", HEARTBEAT, "schema", set_("data.target_session_id", "agent-1"))
bad("heartbeat_lease_empty", HEARTBEAT, "schema", set_("data.lease_id", ""))

bad("authority_grant_without_operator", AUTHORITY_GRANT, "schema", del_("data.operator_id"))
bad("authority_grant_without_ttl", AUTHORITY_GRANT, "schema", del_("data.lease_ttl_ms"))
bad("authority_revoke_with_operator", AUTHORITY_REVOKE, "schema", set_("data.operator_id", "web-bob"))
bad("authority_unknown_op", AUTHORITY_GRANT, "schema", set_("data.op", "steal"))
bad("authority_missing_id", AUTHORITY_GRANT, "schema", del_("data.id"))
bad("authority_missing_window", AUTHORITY_GRANT, "schema", del_("data.window_id"))
bad("authority_id_with_space", AUTHORITY_GRANT, "schema", set_("data.id", "a 7"))

for action, params in (
    ("arm", {"relative_altitude_m": 2.0}),
    ("land", {"speed_m_s": 1.0}),
    ("abort", {"id": "c-1"}),
):
    message = copy.deepcopy(command("c-0200", action, params, "discrete"))
    bad("command_%s_with_params" % action, message, "schema")
bad("command_takeoff_without_altitude", CMD_TAKEOFF, "schema", del_("data.params.relative_altitude_m"))
bad("command_takeoff_altitude_out_of_range", CMD_TAKEOFF, "schema", set_("data.params.relative_altitude_m", 200.0))
bad("command_takeoff_as_task", CMD_TAKEOFF, "schema", set_("data.kind", "task"))
bad("command_goto_as_discrete", CMD_GOTO_WGS84, "schema", set_("data.kind", "discrete"))
bad("command_goto_without_position", CMD_GOTO_WGS84, "schema", del_("data.params.position"))
bad("command_goto_wgs84_without_latitude", CMD_GOTO_WGS84, "schema", del_("data.params.position.latitude_deg"))
bad("command_goto_enu_without_up", CMD_GOTO_ENU, "schema", del_("data.params.position.up_m"))
bad("command_goto_unknown_frame", CMD_GOTO_WGS84, "schema", set_("data.params.position.frame", "ned"))
bad("command_velocity_unknown_op", CMD_VELOCITY_START, "schema", set_("data.params.op", "pause"))
bad("command_velocity_without_op", CMD_VELOCITY_START, "schema", del_("data.params.op"))
bad("command_unknown_action", CMD_ARM, "schema", set_("data.action", "hold"))
bad("command_missing_lease", CMD_ARM, "schema", del_("data.lease_id"))
bad("command_missing_window", CMD_ARM, "schema", del_("data.window_id"))
bad("command_id_with_space", CMD_ARM, "schema", set_("data.id", "c 0001"))
bad("command_missing_target_session", CMD_ARM, "schema", del_("data.target_session_id"))

bad("ack_missing_id", ACK, "schema", del_("data.id"))
bad("ack_id_too_long", ACK, "schema", set_("data.id", "c" * 49))

bad("result_unknown_status", RESULT_OK, "schema", set_("data.status", "accepted"))
bad("result_success_with_failure_code", RESULT_OK, "schema", set_("data.code", "TASK_TIMEOUT"))
bad("result_cancelled_with_failure_code", agent("result", {"id": "c-1", "status": "cancelled", "code": "TASK_PREEMPTED", "message": ""}), "schema", set_("data.code", "EXECUTION_FAILED"))
bad("result_unknown_with_failure_code", agent("result", {"id": "c-1", "status": "unknown", "code": "RESULT_UNKNOWN", "message": ""}), "schema", set_("data.code", "EXECUTION_FAILED"))
bad("result_message_too_long", RESULT_OK, "schema", set_("data.message", "x" * 161))
bad("result_rejected_with_success_code", RESULT_OK, "semantics", set_("data.status", "rejected"))
bad("result_failed_with_success_code", RESULT_OK, "semantics", set_("data.status", "failed"))

bad("velocity_missing_yaw_rate", VELOCITY, "schema", del_("data.yaw_rate_deg_s"))
bad("velocity_forward_out_of_range", VELOCITY, "schema", set_("data.forward_m_s", 30.0))
bad("velocity_yaw_rate_out_of_range", VELOCITY, "schema", set_("data.yaw_rate_deg_s", 400.0))
bad("velocity_missing_lease", VELOCITY, "schema", del_("data.lease_id"))

bad("state_missing_facts", STATE_AIR, "schema", del_("data.facts"))
bad("state_missing_pose", STATE_AIR, "schema", del_("data.pose"))
bad("state_facts_missing_control", STATE_AIR, "schema", del_("data.facts.control"))
bad("state_in_air_and_landed", STATE_AIR, "schema", set_("data.facts.landed", True))
bad("state_heading_360", STATE_AIR, "schema", set_("data.pose.heading_deg", 360.0))
bad("state_heading_negative", STATE_AIR, "schema", set_("data.pose.heading_deg", -1.0))
bad("state_heading_string", STATE_AIR, "schema", set_("data.pose.heading_deg", "137"))
bad("state_position_missing_up", STATE_AIR, "schema", del_("data.pose.position_enu_m.up"))
bad("state_battery_all_null", STATE_AIR, "schema", set_("data.battery.remaining_percent", None), set_("data.battery.voltage_v", None), set_("data.battery.current_a", None))
bad("state_home_age_not_null", STATE_AIR, "schema", set_("data.home.age_ms", 0))
bad("state_task_unknown_phase", STATE_AIR, "schema", set_("data.task.phase", "enroute"))
bad("state_task_action_not_goto", STATE_AIR, "schema", set_("data.task.action", "takeoff"))
bad("state_task_percent_over_100", STATE_AIR, "schema", set_("data.task.percent", 140.0))
bad("state_gps_fix_type_out_of_range", STATE_AIR, "schema", set_("data.gps.fix_type", 9))
bad("state_latitude_out_of_range", STATE_AIR, "schema", set_("data.gps.latitude_deg", 91.0))
bad("state_facts_stale", STATE_AIR, "semantics", set_("data.facts.age_ms", 1500))
bad("state_pose_stale", STATE_AIR, "semantics", set_("data.pose.age_ms", 1001))
bad("state_gps_stale", STATE_AIR, "semantics", set_("data.gps.age_ms", 1001))
bad("state_battery_stale", STATE_AIR, "semantics", set_("data.battery.age_ms", 6000))
bad("state_task_stale", STATE_AIR, "semantics", set_("data.task.age_ms", 2500))
bad("state_disconnected_with_flight_facts", STATE_AIR, "semantics", set_("data.facts.connected", False))
bad("state_control_active_without_ready", STATE_AIR, "semantics", set_("data.facts.control.ready", False))
bad("state_task_complete_not_finishing", STATE_AIR, "semantics", set_("data.task.percent", 100.0))
bad("state_task_group_null", STATE_AIR, "schema", set_("data.task", None))
bad("state_battery_group_null", STATE_AIR, "schema", set_("data.battery", None))

bad("event_unknown_code", EVENT, "schema", set_("data.code", "TAKEOFF_DONE"))
bad("event_unknown_severity", EVENT, "schema", set_("data.severity", "warn"))
bad("event_missing_at_ms", EVENT, "schema", del_("data.at_ms"))
bad("event_missing_id", EVENT, "schema", del_("data.id"))

bad("error_success_code", ERROR, "semantics", set_("data.code", "ACCEPTED"))
bad("error_message_too_long", ERROR, "schema", set_("data.message", "x" * 161))
bad("error_missing_message", ERROR, "schema", del_("data.message"))

bad("bye_unknown_reason", BYE, "schema", set_("data.reason", "reboot"))

# ------------------------------------------------------------- v2.1 additions
# Everything below is additive: no v2.0 vector changed verdict or layer.

# 变更 1：离散动作按能力声明超时上限（B418）
ok("hello_timeout_takeoff",
   with_ops(HELLO, set_("data.capabilities.takeoff.timeout_ms", 30000)))

_TIMEOUT_HELLO = copy.deepcopy(HELLO)
for _action, _value in (("arm", 1000), ("disarm", 6000), ("takeoff", 30000),
                        ("land", 120000), ("velocity", 5000), ("abort", 1000)):
    _TIMEOUT_HELLO["data"]["capabilities"][_action]["timeout_ms"] = _value
ok("hello_timeout_all_six_actions", _TIMEOUT_HELLO)

bad("hello_timeout_below_minimum", HELLO, "schema",
    set_("data.capabilities.takeoff.timeout_ms", 999))
bad("hello_timeout_above_maximum", HELLO, "schema",
    set_("data.capabilities.land.timeout_ms", 120001))
bad("hello_timeout_fractional", HELLO, "schema",
    set_("data.capabilities.arm.timeout_ms", 5000.5))

# 变更 2：x- 命名空间全链路（B419 + B704 澄清）
ok("command_x_action_discrete",
   command("c-x01", "x-gimbal-tilt", {"angle_deg": -15.0}, "discrete"))
ok("command_x_action_task",
   command("c-x02", "x-survey", {"radius_m": 5.0}, "task"))
ok("state_task_x_action",
   with_ops(STATE_AIR, set_("data.task.action", "x-survey")))
ok("event_x_code",
   agent("event", {"id": "e-x1", "code": "x-GIMBAL_LOCKED",
                   "severity": "info", "at_ms": TS}, 71))
_XREPORT_HELLO = copy.deepcopy(HELLO)
_XREPORT_HELLO["data"]["reports"] = ["facts", "pose", "battery", "gps", "x-gimbal"]
ok("hello_x_report_group", _XREPORT_HELLO)

bad("command_x_action_bad_case", CMD_ARM, "schema",
    set_("data.action", "x-BadCase"))
bad("command_action_undeclared_word", CMD_ARM, "schema",
    set_("data.action", "unknown_action"))
bad("event_x_code_lowercase", EVENT, "schema", set_("data.code", "x-lower"))
bad("state_task_core_action", STATE_AIR, "schema",
    set_("data.task.action", "takeoff"))

# 变更 3：goto 高度安全包络
_GOTO_ENVELOPE = copy.deepcopy(HELLO)
_GOTO_ENVELOPE["data"]["capabilities"]["goto"]["relative_altitude_m"] = {
    "min": 1.0, "max": 50.0}
ok("hello_goto_altitude_envelope", _GOTO_ENVELOPE)
bad("hello_goto_altitude_below_schema", HELLO, "schema",
    set_("data.capabilities.goto.relative_altitude_m", {"min": 0.05, "max": 50.0}))
bad("hello_goto_altitude_above_schema", HELLO, "schema",
    set_("data.capabilities.goto.relative_altitude_m", {"min": 1.0, "max": 150.0}))
bad("hello_goto_altitude_inverted", HELLO, "semantics",
    set_("data.capabilities.goto.relative_altitude_m", {"min": 20.0, "max": 10.0}))

# 变更 4：state.facts.flight_phase
for _phase, _base in (("ground", STATE_IDLE), ("taking_off", STATE_AIR),
                      ("airborne", STATE_AIR), ("landing", STATE_AIR)):
    ok("state_flight_phase_%s" % _phase,
       with_ops(_base, set_("data.facts.flight_phase", _phase)))
ok("state_flight_phase_null",
   with_ops(STATE_AIR, set_("data.facts.flight_phase", None)))

bad("state_flight_phase_unknown_value", STATE_AIR, "schema",
    set_("data.facts.flight_phase", "hovering"))
bad("state_flight_phase_on_disconnected", STATE_LOST, "semantics",
    set_("data.facts.flight_phase", "ground"))
bad("state_flight_phase_ground_but_in_air", STATE_AIR, "semantics",
    set_("data.facts.flight_phase", "ground"))
bad("state_flight_phase_airborne_but_landed", STATE_IDLE, "semantics",
    set_("data.facts.flight_phase", "airborne"))

document = {
    "contract": "udp-control-protocol-v2.1",
    "wire_version": 2,
    "generated_by": "make_fixtures.py",
    "layers": {
        "wire": "datagram framing: size, utf-8, json, nesting, duplicate keys",
        "schema": "structure and closed enums",
        "semantics": "stateless cross-field rules from behavior.md",
    },
    "cases": cases,
}

with open(OUT, "w", encoding="utf-8", newline="\n") as handle:
    json.dump(document, handle, ensure_ascii=False, indent=2, allow_nan=False)
    handle.write("\n")

valid = sum(1 for case in cases if case["valid"])
print("wrote %d cases (%d valid, %d invalid) to %s" % (len(cases), valid, len(cases) - valid, OUT))
