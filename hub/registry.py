"""Registry of vehicle agents; no transport or operator policy lives here."""

from __future__ import annotations

from .models import Address, DroneRecord


class DroneRegistry:
    def __init__(self, offline_after_s: float = 3.0) -> None:
        self._records: dict[str, DroneRecord] = {}
        self._offline_after_s = offline_after_s

    def get(self, drone_id: str) -> DroneRecord | None:
        return self._records.get(drone_id)

    def all(self) -> list[DroneRecord]:
        return list(self._records.values())

    def online(self, record: DroneRecord, now: float) -> bool:
        return now - record.last_seen_at <= self._offline_after_s

    def register_hello(self, message: dict, address: Address,
                       now: float) -> tuple[DroneRecord, bool]:
        """Register a hello; return ``(record, restarted)``.

        B103: a new session invalidates the old lease, the old state and every
        pending request.  B104: a second live session at another address is a
        conflict, not an implicit reassignment of a human's control target.
        """
        drone_id, session_id = message["drone_id"], message["session_id"]
        record = self._records.get(drone_id)
        if record is None:
            record = DroneRecord(drone_id, address, session_id, message["data"], now)
            self._records[drone_id] = record
            return record, False

        restarted = session_id != record.agent_session_id
        if restarted and self.online(record, now) and address != record.address:
            record.conflict_addresses.add(address)
            record.last_seen_at = now
            return record, False
        if restarted:
            record.address = address
            record.agent_session_id = session_id
            record.hello = message["data"]
            record.latest_window_id = None
            record.latest_window_at = None
            record.lease_id = None
            record.operator_id = None
            record.lease_granted_at = None
            record.state = None
            record.state_at = None
            record.conflict_addresses.clear()
            record.pending.clear()
        else:
            record.address = address
            record.hello = message["data"]
        record.last_seen_at = now
        return record, restarted
