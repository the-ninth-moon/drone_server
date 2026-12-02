"""Window / lease / dedup unit tests: the three safety mechanisms (B2xx-B4xx)."""

import unittest

from sim_uav import contract
from sim_uav.authority import DedupCache, LeaseBook, WindowBook


class Windows(unittest.TestCase):
    def test_fresh_window_is_valid(self):
        book = WindowBook(period_s=0.1, valid_s=0.3)
        issued = book.issue(10.0)["window_id"]
        self.assertTrue(book.is_valid(issued, 10.0))
        self.assertTrue(book.is_valid(issued, 10.29))

    def test_older_window_stays_valid_inside_its_box(self):
        """B202: a window is a time box, not a one-shot token."""
        book = WindowBook(period_s=0.1, valid_s=0.3)
        first = book.issue(10.0)["window_id"]
        book.issue(10.1)
        book.issue(10.2)
        self.assertTrue(book.is_valid(first, 10.25))
        self.assertFalse(book.is_valid(first, 10.35))

    def test_unknown_and_expired_ids_are_rejected(self):
        book = WindowBook(period_s=0.1, valid_s=0.3)
        issued = book.issue(10.0)["window_id"]
        self.assertFalse(book.is_valid(contract.new_uuid(), 10.05))
        self.assertFalse(book.is_valid(None, 10.05))
        self.assertFalse(book.is_valid(issued, 10.4))

    def test_expired_windows_are_pruned(self):
        book = WindowBook(period_s=0.1, valid_s=0.3)
        book.issue(10.0)
        book.issue(10.5)
        self.assertEqual(len(book._windows), 1)

    def test_due_follows_the_period(self):
        book = WindowBook(period_s=0.1, valid_s=0.3)
        book.issue(10.0)
        self.assertFalse(book.due(10.05))
        self.assertTrue(book.due(10.11))


class Leases(unittest.TestCase):
    def setUp(self):
        self.book = LeaseBook(ttl_s=3.0)
        self.lease_id = contract.new_uuid()

    def test_grant_and_renew(self):
        self.book.grant(self.lease_id, "alice", 3.0, 100.0)
        self.assertTrue(self.book.valid(100.5))
        self.assertTrue(self.book.renew(self.lease_id, 102.0))
        self.assertTrue(self.book.valid(104.5))
        self.assertFalse(self.book.valid(105.1))

    def test_expired_lease_cannot_be_resurrected(self):
        """B306/B207: a late heartbeat must not bring a dead lease back."""
        self.book.grant(self.lease_id, "alice", 3.0, 100.0)
        self.assertFalse(self.book.valid(103.5))
        self.assertFalse(self.book.renew(self.lease_id, 103.6))
        self.assertFalse(self.book.valid(103.6))

    def test_unknown_lease_id_does_not_renew(self):
        self.book.grant(self.lease_id, "alice", 3.0, 100.0)
        self.assertFalse(self.book.renew(contract.new_uuid(), 101.0))
        self.assertFalse(self.book.valid(103.1))

    def test_grant_replaces_the_previous_holder(self):
        self.book.grant(self.lease_id, "alice", 3.0, 100.0)
        second = contract.new_uuid()
        self.book.grant(second, "bob", 3.0, 101.0)
        self.assertEqual(self.book.lease_id, second)
        self.assertEqual(self.book.operator_id, "bob")
        self.assertFalse(self.book.renew(self.lease_id, 101.5))

    def test_revoke_clears(self):
        self.book.grant(self.lease_id, "alice", 3.0, 100.0)
        self.book.revoked()
        self.assertFalse(self.book.valid(100.1))
        self.assertIsNone(self.book.lease_id)


class Dedup(unittest.TestCase):
    def setUp(self):
        self.cache = DedupCache(capacity=4, ttl_s=60.0, reserved_slots=2)
        self.key = ("session-a", "c-1")

    def test_fingerprint_is_stable_and_payload_sensitive(self):
        first = {"kind": "discrete", "action": "takeoff",
                 "params": {"relative_altitude_m": 2.0}}
        second = {"kind": "discrete", "action": "takeoff",
                  "params": {"relative_altitude_m": 3.0}}
        self.assertEqual(self.cache.fingerprint(first), self.cache.fingerprint(dict(first)))
        self.assertNotEqual(self.cache.fingerprint(first), self.cache.fingerprint(second))

    def test_remember_lookup_and_complete(self):
        fingerprint = "fp"
        self.cache.remember(self.key, fingerprint, 10.0)
        entry = self.cache.lookup(self.key, 10.1)
        self.assertIsNotNone(entry)
        self.assertFalse(entry.acked)
        self.cache.complete(self.key, {"status": "success"}, 10.2)
        entry = self.cache.lookup(self.key, 10.3)
        self.assertTrue(entry.acked)
        self.assertEqual(entry.result, {"status": "success"})

    def test_entries_expire(self):
        self.cache.remember(self.key, "fp", 10.0)
        self.assertIsNone(self.cache.lookup(self.key, 71.0))

    def test_capacity_evicts_oldest_but_keeps_reserved(self):
        for index in range(4):
            self.cache.remember((("s", "c-%d" % index)), "fp", 10.0 + index)
        self.cache.remember(("s", "abort-1"), "fp", 20.0, reserved=True)
        self.cache.remember(("s", "abort-2"), "fp", 20.1, reserved=True)
        self.assertLessEqual(len(self.cache), 4)
        self.assertIsNotNone(self.cache.lookup(("s", "abort-1"), 20.2))
        self.assertIsNotNone(self.cache.lookup(("s", "abort-2"), 20.2))


if __name__ == "__main__":
    unittest.main()
