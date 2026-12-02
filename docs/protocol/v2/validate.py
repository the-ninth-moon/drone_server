#!/usr/bin/env python3
"""Offline contract checks for UDP Control Protocol v2.1. No network, no flight.

Run: python3 docs/protocol/v2/validate.py [--case ID] [--quiet]
Dependency: jsonschema>=4.18,<5 (JSON Schema Draft 2020-12).

Three independent layers are checked, in this order:

  wire      datagram limits: non-empty, <=1200 bytes, valid UTF-8, JSON object,
            no duplicate keys, no NaN/Infinity, nesting <= 16
  schema    structure: envelope, per-type data, enum values, ranges
  semantics stateless cross-field rules that JSON Schema cannot express
            (freshness ceilings, connected/unknown consistency, ...)

Everything temporal (windows, leases, task lifecycle, retry, dedup) is NOT
covered here; see behavior.md.
"""
import argparse
import json
import math
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

ROOT = Path(__file__).resolve().parent
MAX_BYTES = 1200
MAX_DEPTH = 16

WIRE, SCHEMA, SEMANTICS = "wire", "schema", "semantics"

# Freshness ceilings from behavior.md §4. Enforced as a stateless rule: an agent
# that cannot refresh a group within the ceiling must omit the group instead.
MAX_AGE_MS = {
    "facts": 1000,
    "pose": 1000,
    "gps": 1000,
    "battery": 5000,
    "task": 2000,
    "link": 5000,
}
# Facts that must be null whenever the agent cannot vouch for them.
UNKNOWN_WHEN_DISCONNECTED = (
    "armed",
    "in_air",
    "landed",
    "armable",
    "failsafe",
    "mode",
    "relative_altitude_m",
    "flight_phase",
)
# Codes that can never describe a failure.
SUCCESS_ONLY_CODES = {"ACCEPTED", "ALREADY_SATISFIED"}


class WireError(ValueError):
    pass


class SchemaError(ValueError):
    pass


class SemanticError(ValueError):
    pass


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


def check_wire(raw):
    if not raw:
        raise WireError("empty datagram")
    if len(raw) > MAX_BYTES:
        raise WireError("datagram is %d bytes, limit is %d" % (len(raw), MAX_BYTES))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WireError("invalid utf-8: %s" % exc)
    try:
        message = json.loads(
            text, object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    except ValueError as exc:
        raise WireError("invalid json: %s" % exc)
    if not isinstance(message, dict):
        raise WireError("top level JSON value is not an object")
    try:
        _walk(message)
    except (ValueError, RecursionError) as exc:
        raise WireError(str(exc))
    return message


def check_semantics(message):
    kind, data = message["type"], message["data"]

    if kind == "hello":
        reports = data["reports"]
        for required in ("facts", "pose"):
            if required not in reports:
                raise SemanticError("hello.reports must declare %r" % required)
        timing = data["timing"]
        if timing["window_period_ms"] >= timing["window_ms"]:
            raise SemanticError(
                "hello.timing.window_period_ms must be less than window_ms"
            )
        takeoff = data["capabilities"].get("takeoff")
        if takeoff is not None:
            span = takeoff["relative_altitude_m"]
            if span["min"] >= span["max"]:
                raise SemanticError("takeoff.relative_altitude_m min must be < max")
        goto = data["capabilities"].get("goto")
        if goto is not None:
            if goto["acceptance_radius_m"] >= goto["max_distance_m"]:
                raise SemanticError("goto.acceptance_radius_m must be < max_distance_m")
            span = goto.get("relative_altitude_m")
            if span is not None and span["min"] >= span["max"]:
                raise SemanticError("goto.relative_altitude_m min must be < max")

    elif kind == "state":
        for group, ceiling in MAX_AGE_MS.items():
            block = data.get(group)
            if block is None:
                continue
            age = block["age_ms"]
            if age > ceiling:
                raise SemanticError(
                    "state.%s.age_ms is %d, ceiling is %d" % (group, age, ceiling)
                )
        facts = data["facts"]
        if facts["connected"] is False:
            asserted = [key for key in UNKNOWN_WHEN_DISCONNECTED
                        if facts.get(key) is not None]
            if asserted:
                raise SemanticError(
                    "disconnected agent asserts unknown facts: %s" % ", ".join(asserted)
                )
            control = facts["control"]
            if control["active"] or control["ready"]:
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
                raise SemanticError(
                    "result status %r cannot carry code %r"
                    % (data["status"], data["code"])
                )

    elif kind == "error":
        if data["code"] in SUCCESS_ONLY_CODES:
            raise SemanticError("error cannot carry success code %r" % data["code"])


def validate(raw, validator):
    message = check_wire(raw)
    try:
        validator.validate(message)
    except ValidationError as exc:
        raise SchemaError(exc.message)
    check_semantics(message)
    return message


def classify(raw, validator):
    """Return (ok, layer, reason)."""
    try:
        message = validate(raw, validator)
    except WireError as exc:
        return False, WIRE, str(exc), None
    except SchemaError as exc:
        return False, SCHEMA, str(exc), None
    except SemanticError as exc:
        return False, SEMANTICS, str(exc), None
    return True, None, "", message


def encode(case):
    if "message" in case:
        return json.dumps(
            case["message"], ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    if "raw_utf8" in case:
        return case["raw_utf8"].encode("utf-8")
    return bytes.fromhex(case["raw_hex"])


def coverage(messages):
    types, codes, events, actions, frames, severities, statuses = (
        set(),
        set(),
        set(),
        set(),
        set(),
        set(),
        set(),
    )
    x_actions, x_events, x_reports = set(), set(), set()
    for message in messages:
        kind, data = message["type"], message["data"]
        types.add(kind)
        if kind == "result":
            codes.add(data["code"])
            statuses.add(data["status"])
        elif kind == "error":
            codes.add(data["code"])
        elif kind == "event":
            events.add(data["code"])
            if data["code"].startswith("x-"):
                x_events.add(data["code"])
            severities.add(data["severity"])
        elif kind == "command":
            actions.add(data["action"])
            if data["action"].startswith("x-"):
                x_actions.add(data["action"])
            position = data["params"].get("position")
            if position:
                frames.add(position["frame"])
        elif kind == "state":
            task = data.get("task")
            if task is not None and task["action"].startswith("x-"):
                x_actions.add(task["action"])
        elif kind == "hello":
            actions.update(data["capabilities"])
            x_reports.update(group for group in data["reports"]
                             if group.startswith("x-"))
    return {
        "type": types,
        "code": codes,
        "event_code": events,
        "action": actions,
        "frame": frames,
        "severity": severities,
        "status": statuses,
        "x_action": x_actions,
        "x_event": x_events,
        "x_report": x_reports,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", default=[], help="only run this id")
    parser.add_argument("--quiet", action="store_true", help="summary only")
    args = parser.parse_args(argv)

    schema = json.loads((ROOT / "message.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    document = json.loads((ROOT / "fixtures.json").read_text(encoding="utf-8"))
    cases = document["cases"]

    failures, ids, accepted = [], set(), []
    for case in cases:
        if args.case and case["id"] not in args.case:
            continue
        if case["id"] in ids:
            failures.append("%s: duplicate case id" % case["id"])
            continue
        ids.add(case["id"])
        forms = {"message", "raw_utf8", "raw_hex"} & set(case)
        if len(forms) != 1:
            failures.append("%s: expected exactly one input representation" % case["id"])
            continue
        try:
            raw = encode(case)
        except ValueError as exc:
            failures.append("%s: cannot encode case: %s" % (case["id"], exc))
            continue

        ok, layer, reason, message = classify(raw, validator)
        expected_layer = case.get("layer")
        if ok != case["valid"]:
            failures.append(
                "%s: expected valid=%s, got %s (%s: %s)"
                % (case["id"], case["valid"], ok, layer, reason)
            )
        elif not ok and expected_layer and expected_layer != layer:
            failures.append(
                "%s: expected failure layer %r, got %r (%s)"
                % (case["id"], expected_layer, layer, reason)
            )
        if ok:
            accepted.append(message)
            if not args.quiet:
                print("ok   %-40s %s" % (case["id"], message["type"]))

    if not args.case:
        seen = coverage(accepted)
        required = {
            "type": set(schema["properties"]["type"]["enum"]),
            "code": set(schema["$defs"]["code"]["enum"]),
            "event_code": set(schema["$defs"]["core_event_code"]["enum"]),
            "action": set(schema["$defs"]["core_action"]["enum"]),
            "frame": {"wgs84", "enu"},
            "severity": {"info", "warning", "critical"},
            "status": set(schema["$defs"]["result"]["properties"]["status"]["enum"]),
        }
        for label, expected in required.items():
            missing = expected - seen[label]
            if missing:
                failures.append(
                    "coverage: no valid vector for %s %s"
                    % (label, ", ".join(sorted(missing)))
                )
        # v2.1: the x- namespace must be exercised by at least one vector per
        # place it is allowed, otherwise the widening is untested.
        for label in ("x_action", "x_event", "x_report"):
            if not seen[label]:
                failures.append("coverage: no valid vector using an %s" % label)

    if failures:
        print("\n".join(failures))
        return 1
    print(
        "PASS: %d vectors (%d valid, %d invalid) across %d message types; "
        "wire + schema + stateless semantics."
        % (
            len(ids),
            len(accepted),
            len(ids) - len(accepted),
            len({m["type"] for m in accepted}),
        )
    )
    print("Temporal behavior (window, lease, task, retry, dedup) NOT tested here; see behavior.md.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
