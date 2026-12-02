"""End-to-end L2 acceptance: the 12 conformance scenarios over real UDP.

The agent runs in its own thread and socket; the harness is a black-box fake Hub
that only knows the shared contract module. This is the gate that says "an agent
is aligned", so it is deliberately not mocked.
"""

import asyncio
import importlib.util
import threading
import unittest
from pathlib import Path

from sim_uav.agent import SimAgent
from sim_uav.config import from_dict
from sim_uav.runtime import SimRuntime

TOOLS = Path(__file__).resolve().parents[1] / "tools"
_spec = importlib.util.spec_from_file_location("conformance_tool", TOOLS / "conformance.py")
conformance = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(conformance)


class ConformanceEndToEnd(unittest.TestCase):
    def setUp(self):
        self.hub = conformance.FakeHub(listen_host="127.0.0.1", listen_port=0)
        config = from_dict({
            "local_port": 0,
            "hub_host": "127.0.0.1",
            "hub_port": self.hub.port,
            "status_interval_s": 0.0,
        })
        self.agent = SimAgent(config)
        self.runtime = SimRuntime(self.agent, config)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()
        self.assertTrue(self.runtime.bound_event.wait(5.0), "runtime did not bind")

    def _serve(self):
        try:
            asyncio.run(self.runtime.run())
        except Exception:  # pragma: no cover - surfaced through the test failure
            raise

    def tearDown(self):
        self.runtime.stop()
        self.thread.join(timeout=5.0)
        self.hub.sock.close()

    def test_all_twelve_scenarios(self):
        ok, results = conformance.run_scenarios(self.hub)
        failures = ["%s: %s" % (name, error) for name, passed, _, error, _ in results
                    if not passed]
        self.assertEqual(failures, [], "\n".join(failures))
        self.assertEqual(len(results), 12)
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
