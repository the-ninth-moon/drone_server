"""Receive windows, control lease and request de-duplication (behavior.md §2-§4).

These three mechanisms are the whole safety story of the contract, so they live
in one small module with no I/O and no clock of their own: every call takes the
current monotonic time, which makes them directly testable and keeps the agent's
event loop the only source of time.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from . import contract


class WindowBook:
    """Agent-issued receive windows (B201-B207).

    A window is a *time box*, not a one-shot token: any number of commands and
    velocity samples may reference the same ``window_id`` while it is valid
    (B202). Replay protection comes from the box always being short-lived.
    """

    def __init__(self, period_s: float, valid_s: float) -> None:
        self.period_s = max(period_s, 0.01)
        self.valid_s = valid_s
        self._windows: dict[str, float] = {}
        self._latest: str | None = None
        self._next_at = 0.0

    def due(self, now: float) -> bool:
        return now >= self._next_at

    def issue(self, now: float) -> dict:
        window_id = contract.new_uuid()
        # Keep every window issued inside its validity box, not just the newest:
        # B202 allows a command to reference any window that has not expired,
        # and a Hub that is 150 ms behind is still perfectly legal.
        self._windows[window_id] = now
        self._latest = window_id
        self._prune(now)
        self._next_at = now + self.period_s
        return {"window_id": window_id, "valid_for_ms": int(round(self.valid_s * 1000))}

    @property
    def latest(self) -> str | None:
        return self._latest

    def is_valid(self, window_id: str | None, now: float) -> bool:
        if window_id is None:
            return False
        issued_at = self._windows.get(window_id)
        if issued_at is None:
            return False
        if now - issued_at > self.valid_s:
            self._windows.pop(window_id, None)
            return False
        return True

    def _prune(self, now: float) -> None:
        for window_id, issued_at in list(self._windows.items()):
            if now - issued_at > self.valid_s:
                self._windows.pop(window_id, None)


@dataclass
class Lease:
    lease_id: str
    operator_id: str
    granted_at: float


class LeaseBook:
    """Single-holder control lease, renewed only by a matching heartbeat (B301-B307)."""

    def __init__(self, ttl_s: float = 3.0) -> None:
        self.ttl_s = ttl_s
        self.lease: Lease | None = None
        self._last_renew = -1e9

    def grant(self, lease_id: str, operator_id: str, ttl_s: float, now: float) -> None:
        self.lease = Lease(lease_id=lease_id, operator_id=operator_id, granted_at=now)
        self._last_renew = now
        if ttl_s > 0:
            self.ttl_s = ttl_s

    def renew(self, lease_id: str, now: float) -> bool:
        """Renew only when the id still matches; never resurrect a stale lease."""
        if self.lease is None or self.lease.lease_id != lease_id:
            return False
        if self.expired(now):
            return False
        self._last_renew = now
        return True

    def revoked(self) -> None:
        self.lease = None
        self._last_renew = -1e9

    def valid(self, now: float) -> bool:
        return self.lease is not None and not self.expired(now)

    def expired(self, now: float) -> bool:
        return self.lease is not None and now - self._last_renew > self.ttl_s

    @property
    def lease_id(self) -> str | None:
        return None if self.lease is None else self.lease.lease_id

    @property
    def operator_id(self) -> str | None:
        return None if self.lease is None else self.lease.operator_id


@dataclass
class DedupEntry:
    fingerprint: str
    acked: bool
    result: dict | None
    stored_at: float
    reserved: bool


class DedupCache:
    """Request de-duplication keyed by ``session_id + id`` (B401-B403).

    ``result`` is filled in later for tasks, so a retransmission that arrives
    while the task is still running replays the ack only -- never a second
    execution.
    """

    def __init__(self, capacity: int = 256, ttl_s: float = 60.0,
                 reserved_slots: int = 16) -> None:
        self.capacity = capacity
        self.ttl_s = ttl_s
        self.reserved_slots = reserved_slots
        self._entries: dict = {}

    def fingerprint(self, data: dict) -> str:
        payload = {key: data[key] for key in
                   ("kind", "action", "params", "op", "operator_id", "lease_ttl_ms")
                   if key in data}
        return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False)

    def lookup(self, key, now: float) -> DedupEntry | None:
        self._expire(now)
        return self._entries.get(key)

    def remember(self, key, fingerprint: str, now: float, *,
                 acked: bool = False, reserved: bool = False) -> DedupEntry:
        self._expire(now)
        entry = self._entries.get(key)
        if entry is None:
            entry = DedupEntry(fingerprint=fingerprint, acked=acked, result=None,
                               stored_at=now, reserved=reserved)
            self._entries[key] = entry
        else:
            entry.fingerprint = fingerprint
            entry.acked = entry.acked or acked
            entry.reserved = entry.reserved or reserved
        self._evict(now)
        return entry

    def complete(self, key, result: dict, now: float) -> None:
        self._expire(now)
        entry = self._entries.get(key)
        if entry is None:
            return
        entry.result = result
        entry.acked = True
        self._evict(now)

    def _expire(self, now: float) -> None:
        stale = [key for key, entry in self._entries.items()
                 if now - entry.stored_at > self.ttl_s]
        for key in stale:
            self._entries.pop(key, None)

    def _evict(self, now: float) -> None:
        if len(self._entries) <= self.capacity:
            return
        reserved = [key for key, entry in self._entries.items() if entry.reserved]
        victims = [key for key, entry in self._entries.items() if not entry.reserved]
        while len(self._entries) > self.capacity:
            pool = victims or reserved
            if not pool:
                return
            oldest = min(pool, key=lambda key: self._entries[key].stored_at)
            pool.remove(oldest)
            self._entries.pop(oldest, None)

    def __len__(self) -> int:
        return len(self._entries)
