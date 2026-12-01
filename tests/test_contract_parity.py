"""The Hub must run the exact same contract module as the reference agent.

Two repositories, one contract: `hub/contract.py` is a verbatim copy of
`sim_uav/sim_uav/contract.py`, and this test fails the moment they drift.
"""

from __future__ import annotations

import hashlib
import unittest
from pathlib import Path

HUB_COPY = Path(__file__).resolve().parents[1] / "hub" / "contract.py"
SIM_COPY = Path(__file__).resolve().parents[2] / "sim_uav" / "sim_uav" / "contract.py"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ContractParity(unittest.TestCase):
    @unittest.skipUnless(SIM_COPY.exists(), "sibling sim_uav checkout is required")
    def test_hub_and_agent_run_the_same_file(self):
        self.assertEqual(digest(HUB_COPY), digest(SIM_COPY),
                         "hub/contract.py must be a verbatim copy of "
                         "sim_uav/sim_uav/contract.py")

    def test_contract_is_the_only_validator(self):
        """No second validator: the Hub must not import jsonschema any more."""
        for path in (Path(__file__).resolve().parents[1] / "hub").glob("*.py"):
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("import jsonschema", source, path.name)
            self.assertNotIn("from jsonschema", source, path.name)


if __name__ == "__main__":
    unittest.main()
