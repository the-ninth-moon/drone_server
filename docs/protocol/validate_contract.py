#!/usr/bin/env python3
"""Offline checks only; no network, ROS imports, or flight commands.

Run: python3 docs/protocol/validate_contract.py
Dependency: jsonschema>=4.18,<5 (JSON Schema Draft 2020-12).
This verifies static vectors; behavioral scenarios still require P1/P2 tests.
"""
import json
import math
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent
MAX_BYTES = 1200
MAX_DEPTH = 16


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError("non-finite constant: " + value)


def walk(value, depth=0):
    if isinstance(value, (dict, list)):
        if depth + 1 > MAX_DEPTH:
            raise ValueError("maximum nesting exceeded")
        for child in (value.values() if isinstance(value, dict) else value):
            walk(child, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite number")


def semantic_check(message):
    kind, data = message["type"], message["data"]
    if kind == "hello":
        caps, limits = set(data["capabilities"]), data["limits"]
        for capability, name in (("takeoff", "takeoff_relative_altitude_m"),
                                 ("velocity_body", "velocity_body")):
            if (capability in caps) != (limits[name] is not None):
                raise ValueError("capability and limits disagree")
        altitude = limits["takeoff_relative_altitude_m"]
        if altitude is not None and altitude["min"] > altitude["max"]:
            raise ValueError("min exceeds max")
        if "velocity_body" in caps and not {
            "velocity_control_start", "velocity_control_stop", "land"
        }.issubset(caps):
            raise ValueError("missing velocity capability dependencies")
    if kind in ("telemetry", "battery"):
        maximum = 5000 if kind == "battery" else 1000
        if data["sample_age_ms"] > maximum:
            raise ValueError("stale telemetry")
    if kind == "vehicle_state":
        fields = ("armed", "in_air", "landed", "velocity_control_active",
                  "velocity_control_ready", "failsafe", "armable",
                  "flight_mode", "relative_altitude_m")
        age = data["sample_age_ms"]
        if not data["connected"] or age is None or age > 1000:
            if any(data[key] is not None for key in fields):
                raise ValueError("unknown/stale state contains asserted flight facts")
        if age is None and data["sample_timestamp_ms"] is not None:
            raise ValueError("timestamp without any sample")
        if not data["connected"] and data["status"] == "connected":
            raise ValueError("connection status contradiction")


def validate_wire(raw, validator):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("empty or oversized datagram")
    message = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                         parse_constant=reject_constant)
    walk(message)
    validator.validate(message)
    semantic_check(message)
    return message


def main():
    schema = json.loads((ROOT / "message.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    cases = json.loads((ROOT / "fixtures.json").read_text(encoding="utf-8"))["cases"]
    failures, covered, ids = [], set(), set()
    valid_count = 0
    for case in cases:
        if case["id"] in ids:
            failures.append(case["id"] + ": duplicate case id")
        ids.add(case["id"])
        forms = set(case) & {"message", "raw_utf8", "raw_hex"}
        if len(forms) != 1:
            failures.append(case["id"] + ": expected exactly one input representation")
            continue
        if "message" in case:
            raw = json.dumps(case["message"], ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        elif "raw_utf8" in case:
            raw = case["raw_utf8"].encode("utf-8")
        else:
            raw = bytes.fromhex(case["raw_hex"])
        actual, reason = True, ""
        try:
            message = validate_wire(raw, validator)
        except (ValueError, RecursionError) as exc:
            actual, reason = False, str(exc)
        except Exception as exc:
            # Only jsonschema validation failures are expected here.
            from jsonschema.exceptions import ValidationError
            if not isinstance(exc, ValidationError):
                raise
            actual, reason = False, exc.message
        if actual != case["valid"]:
            failures.append(case["id"] + ": " + (reason or "unexpectedly accepted"))
        if actual and case["valid"]:
            valid_count += 1
            covered.add(message["type"])
    missing = set(schema["properties"]["type"]["enum"]) - covered
    if missing:
        failures.append("message types missing valid examples: " + str(sorted(missing)))
    if failures:
        print("\n".join(failures))
        return 1
    print(f"PASS: {len(cases)} vectors ({valid_count} valid, "
          f"{len(cases) - valid_count} invalid); {len(covered)} message types; "
          "Schema + wire limits + stateless semantics.")
    print("Temporal lease, cache, flight and network behavior NOT tested; see 行为验收.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
