"""Strict V1 wire validation and message construction for the Hub."""

from __future__ import annotations

import json
import math
import time
import uuid
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

MAX_PACKET_BYTES = 1200
MAX_JSON_DEPTH = 16


class ProtocolError(ValueError):
    """A non-executable or malformed V1 datagram."""


def _reject_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _validate_tree(value: Any, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ProtocolError("JSON nesting exceeds 16")
    if isinstance(value, float) and not math.isfinite(value):
        raise ProtocolError("non-finite JSON number")
    if isinstance(value, dict):
        for item in value.values():
            _validate_tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_tree(item, depth + 1)


_schema_path = Path(__file__).resolve().parents[1] / "docs" / "protocol" / "message.schema.json"
_validator = Draft202012Validator(json.loads(_schema_path.read_text(encoding="utf-8")))


def _validate_static_semantics(message: dict[str, Any]) -> None:
    """Rules intentionally beyond JSON Schema, kept identical to P0 vectors."""
    kind, data = message["type"], message["data"]
    if kind == "hello":
        capabilities, limits = set(data["capabilities"]), data["limits"]
        for capability, name in (("takeoff", "takeoff_relative_altitude_m"), ("velocity_body", "velocity_body")):
            if (capability in capabilities) != (limits[name] is not None):
                raise ProtocolError("capability and limits disagree")
        altitude = limits["takeoff_relative_altitude_m"]
        if altitude is not None and altitude["min"] > altitude["max"]:
            raise ProtocolError("minimum takeoff altitude exceeds maximum")
        if "velocity_body" in capabilities and not {"velocity_control_start", "velocity_control_stop", "land"}.issubset(capabilities):
            raise ProtocolError("velocity capability dependencies missing")
    if kind in {"telemetry", "battery"}:
        if data["sample_age_ms"] > (5000 if kind == "battery" else 1000):
            raise ProtocolError("stale telemetry")
    if kind == "vehicle_state":
        fields = ("armed", "in_air", "landed", "velocity_control_active", "velocity_control_ready", "failsafe", "armable", "flight_mode", "relative_altitude_m")
        age = data["sample_age_ms"]
        if not data["connected"] or age is None or age > 1000:
            if any(data[field] is not None for field in fields):
                raise ProtocolError("unknown or stale state asserts flight facts")
        if age is None and data["sample_timestamp_ms"] is not None:
            raise ProtocolError("timestamp without sample")
        if not data["connected"] and data["status"] == "connected":
            raise ProtocolError("connection status contradiction")


def parse_datagram(raw: bytes) -> dict[str, Any]:
    """Decode one V1 datagram, rejecting ambiguous or malformed JSON."""
    if not raw or len(raw) > MAX_PACKET_BYTES:
        raise ProtocolError("packet must contain 1..1200 bytes")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_pairs)
    except UnicodeDecodeError as exc:
        raise ProtocolError("invalid UTF-8") from exc
    except (json.JSONDecodeError, ProtocolError) as exc:
        raise ProtocolError(str(exc)) from exc
    _validate_tree(value)
    errors = sorted(_validator.iter_errors(value), key=lambda error: list(error.absolute_path))
    if errors:
        path = ".".join(str(part) for part in errors[0].absolute_path) or "message"
        raise ProtocolError(f"{path}: {errors[0].message}")
    _validate_static_semantics(value)
    return value


def build_message(kind: str, drone_id: str, session_id: str, sequence: int, data: dict[str, Any]) -> bytes:
    """Create a canonical V1 message and validate it before sending."""
    message = {
        "version": 1,
        "type": kind,
        "drone_id": drone_id,
        "session_id": session_id,
        "sequence": sequence,
        "timestamp_ms": int(time.time() * 1000),
        "data": data,
    }
    raw = json.dumps(message, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) > MAX_PACKET_BYTES:
        raise ProtocolError("outgoing packet exceeds 1200 bytes")
    parse_datagram(raw)
    return raw


def new_session_id() -> str:
    return str(uuid.uuid4())
