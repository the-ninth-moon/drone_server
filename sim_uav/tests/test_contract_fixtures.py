"""The shared contract module must agree with the Hub's fixtures, byte for byte.

This is the anti-drift gate for v2.1: `sim_uav` runs a stdlib-only validator
(no jsonschema, so it can live on a companion computer), and every published
vector must come out the same way -- same verdict, same failing layer.
"""
import json
import unittest
from pathlib import Path

from sim_uav import contract

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "docs/protocol/v2/fixtures.json"
SCHEMA = REPO_ROOT / "docs/protocol/v2/message.schema.json"


def encode(case):
    if "message" in case:
        return json.dumps(case["message"], ensure_ascii=False,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    if "raw_utf8" in case:
        return case["raw_utf8"].encode("utf-8")
    return bytes.fromhex(case["raw_hex"])


class ContractFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = json.loads(FIXTURES.read_text(encoding="utf-8"))
        cls.cases = cls.document["cases"]

    def test_vector_count(self):
        self.assertGreaterEqual(len(self.cases), 249)

    def test_every_vector_matches(self):
        failures = []
        for case in self.cases:
            raw = encode(case)
            ok, layer, reason, message = contract.classify(raw)
            if ok != case["valid"]:
                failures.append("%s: expected valid=%s got %s (%s: %s)"
                                % (case["id"], case["valid"], ok, layer, reason))
            elif not ok and case.get("layer") and case["layer"] != layer:
                failures.append("%s: expected layer %r got %r (%s)"
                                % (case["id"], case["layer"], layer, reason))
        self.assertEqual(failures, [], "\n".join(failures))

    def test_valid_vectors_round_trip(self):
        for case in self.cases:
            if not case["valid"]:
                continue
            message = contract.validate(encode(case))
            self.assertEqual(contract.classify(contract.encode(message))[0], True,
                             case["id"])

    def test_all_message_types_covered(self):
        seen = set()
        for case in self.cases:
            if not case["valid"]:
                continue
            seen.add(contract.validate(encode(case))["type"])
        self.assertEqual(seen, set(contract.MESSAGE_TYPES))


class SchemaParity(unittest.TestCase):
    """The tuples in contract.py must mirror the JSON Schema exactly."""

    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(SCHEMA.read_text(encoding="utf-8"))

    def test_message_types(self):
        self.assertEqual(tuple(self.schema["properties"]["type"]["enum"]),
                         contract.MESSAGE_TYPES)

    def test_codes(self):
        self.assertEqual(tuple(self.schema["$defs"]["code"]["enum"]), contract.CODES)

    def test_event_codes(self):
        self.assertEqual(tuple(self.schema["$defs"]["core_event_code"]["enum"]),
                         contract.EVENT_CODES)

    def test_actions(self):
        self.assertEqual(tuple(self.schema["$defs"]["core_action"]["enum"]),
                         contract.ACTIONS)

    def test_statuses(self):
        self.assertEqual(
            tuple(self.schema["$defs"]["result"]["properties"]["status"]["enum"]),
            contract.STATUSES)

    def test_reports(self):
        self.assertEqual(tuple(self.schema["$defs"]["core_report_group"]["enum"]),
                         contract.REPORTS)

    def test_versions(self):
        self.assertEqual(self.schema["properties"]["version"]["const"], contract.WIRE_VERSION)

    # -- v2.1 ------------------------------------------------------------

    def test_flight_phases(self):
        schema_phases = self.schema["$defs"]["facts"]["properties"]["flight_phase"]["enum"]
        self.assertEqual(tuple(schema_phases), contract.FLIGHT_PHASES)

    def test_vendor_patterns_match(self):
        """contract.is_x_* must use exactly the regex published in the schema."""
        for name, validator in (("x_action", contract.is_x_action),
                                ("x_event_code", contract.is_x_event_code),
                                ("x_report_group", contract.is_x_report_group)):
            pattern = self.schema["$defs"][name]["pattern"]
            self.assertEqual(validator.__globals__["_%s" % name.upper()].pattern,
                             pattern, name)

    def test_vendor_pattern_accepts_and_rejects(self):
        self.assertTrue(contract.is_x_action("x-gimbal-tilt"))
        self.assertFalse(contract.is_x_action("x-BadCase"))
        self.assertFalse(contract.is_x_action("unknown_action"))
        self.assertTrue(contract.is_x_event_code("x-GIMBAL_LOCKED"))
        self.assertFalse(contract.is_x_event_code("x-lower"))
        self.assertTrue(contract.is_x_report_group("x-gimbal"))
        self.assertFalse(contract.is_x_report_group("x-Gimbal"))

    def test_timeout_bounds_match_schema(self):
        bounds = self.schema["$defs"]["action_timeout_ms"]
        self.assertEqual((bounds["minimum"], bounds["maximum"]), (1000, 120000))


if __name__ == "__main__":
    unittest.main()
