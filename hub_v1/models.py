"""Small immutable-boundary models owned by the V1 Hub."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


Address = tuple[str, int]


@dataclass
class PendingRequest:
    drone_id: str
    sequence: int
    kind: str
    operator_id: str | None
    created_at: float
    wire: bytes
    last_sent_at: float
    attempts: int = 1
    acknowledged: bool = False
    result: dict[str, Any] | None = None


@dataclass
class DroneRecord:
    drone_id: str
    address: Address
    agent_session_id: str
    hello: dict[str, Any]
    last_seen_at: float
    latest_window_id: str | None = None
    latest_window_at: float | None = None
    lease_id: str | None = None
    controller_operator_id: str | None = None
    conflict_addresses: set[Address] = field(default_factory=set)
    vehicle_state: dict[str, Any] | None = None
    telemetry: dict[str, Any] | None = None
    battery: dict[str, Any] | None = None
    pending: dict[int, PendingRequest] = field(default_factory=dict)

    @property
    def conflicted(self) -> bool:
        return bool(self.conflict_addresses)
