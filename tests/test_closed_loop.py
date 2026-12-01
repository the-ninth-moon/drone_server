"""Closed loop: the real Hub and the reference agent, over real UDP.

This is the test that proves the two implementations agree, not just that each
one agrees with itself.  It skips when the sibling `sim_uav` checkout is absent.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import unittest
from pathlib import Path

from hub.runtime import HubRuntime

SIM_ROOT = Path(__file__).resolve().parents[2] / "sim_uav"
if str(SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(SIM_ROOT))

try:  # pragma: no cover - optional sibling repository
    from sim_uav.agent import SimAgent
    from sim_uav.config import from_dict as sim_config
    from sim_uav.runtime import SimRuntime
    HAVE_SIM = True
except Exception:  # pragma: no cover
    HAVE_SIM = False

DRONE = "sim-drone-01"
OPERATOR = "web-test"


class HubThread:
    """Run the Hub on its own event loop and proxy control calls onto it."""

    def __init__(self) -> None:
        self.runtime = HubRuntime("127.0.0.1", 0)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        assert self.ready.wait(5.0), "hub did not start"

    def _run(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self.runtime.start())
        self.ready.set()
        self.loop.run_forever()

    def call(self, fn, *args, timeout: float = 5.0):
        async def invoke():
            return fn(*args)
        future = asyncio.run_coroutine_threadsafe(invoke(), self.loop)
        return future.result(timeout)

    def snapshot(self):
        return self.call(self.runtime.control.snapshot)

    def close(self) -> None:
        try:
            asyncio.run_coroutine_threadsafe(self.runtime.stop(), self.loop).result(5.0)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5.0)


class SimThread:
    def __init__(self, hub_port: int) -> None:
        config = sim_config({
            "local_port": 0,
            "hub_host": "127.0.0.1",
            "hub_port": hub_port,
            "status_interval_s": 0.0,
        })
        self.agent = SimAgent(config)
        self.runtime = SimRuntime(self.agent, config)
        self.thread = threading.Thread(target=lambda: asyncio.run(self.runtime.run()),
                                       daemon=True)
        self.thread.start()
        assert self.runtime.bound_event.wait(5.0), "sim did not bind"

    def close(self) -> None:
        self.runtime.stop()
        self.thread.join(timeout=5.0)


@unittest.skipUnless(HAVE_SIM, "sibling sim_uav checkout is required")
class ClosedLoop(unittest.TestCase):
    def setUp(self) -> None:
        self.hub = HubThread()
        self.sim = SimThread(self.hub.runtime.bound_port)
        self.addCleanup(self.sim.close)
        self.addCleanup(self.hub.close)

    # -- helpers ---------------------------------------------------------

    def wait_for(self, predicate, timeout=25.0, what="condition"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            snapshot = self.drone()
            if snapshot is not None and predicate(snapshot):
                return snapshot
            time.sleep(0.05)
        self.fail("timed out waiting for %s; last snapshot: %s"
                  % (what, self.drone()))

    def drone(self):
        for record in self.hub.snapshot():
            if record["drone_id"] == DRONE:
                return record
        return None

    def call(self, fn, *args):
        try:
            return self.hub.call(fn, OPERATOR, DRONE, *args)
        except Exception as exc:  # ControlError carries the contract code
            self.fail("hub refused %s: %s" % (getattr(fn, "__name__", fn), exc))

    # -- the loop --------------------------------------------------------

    def test_full_mission_over_udp(self):
        record = self.wait_for(lambda item: item["online"], 20.0, "hello")
        self.assertEqual(record["vehicle"]["model"], "SimUAV")
        self.assertTrue(record["state"], "agent must publish state")

        self.call(self.hub.runtime.control.grant)
        self.wait_for(lambda item: item["lease_active"], 10.0, "lease")

        self.call(self.hub.runtime.control.command, "arm")
        self.wait_for(lambda item: item["state"]["facts"]["armed"] is True, 10.0, "armed")

        self.call(self.hub.runtime.control.command, "takeoff",
                  {"relative_altitude_m": 2.5})
        self.wait_for(lambda item: item["state"]["facts"]["in_air"] is True, 20.0,
                      "airborne")
        # The agent gates manual control on 500 ms of vertical stability
        # (contract §5.6), exactly like the UI does.
        self.wait_for(lambda item: item["state"]["facts"]["control"]["ready"] is True,
                      10.0, "velocity control ready")

        self.call(self.hub.runtime.control.command, "velocity", {"op": "start"})
        self.wait_for(lambda item: item["state"]["facts"]["control"]["active"] is True,
                      15.0, "velocity channel")
        for _ in range(6):
            self.call(self.hub.runtime.control.velocity, {"forward_m_s": 1.0})
            time.sleep(0.1)
        self.call(self.hub.runtime.control.velocity, {"forward_m_s": 0.0})
        self.call(self.hub.runtime.control.command, "velocity", {"op": "stop"})

        position = self.drone()["state"]["pose"]["position_enu_m"]
        target = {"frame": "enu", "east_m": position["east"] + 6.0,
                  "north_m": position["north"] + 2.0, "up_m": 2.5}
        self.call(self.hub.runtime.control.command, "goto",
                  {"position": target, "speed_m_s": 2.0})
        record = self.wait_for(
            lambda item: item.get("task") is not None, 10.0, "task started")
        self.assertEqual(record["task"]["action"], "goto")
        self.wait_for(lambda item: item["task"] is None, 30.0, "task finished")
        results = [result for result in self.drone()["results"]
                   if result["action"] == "goto"]
        self.assertTrue(results, "no goto result was recorded")
        self.assertEqual(results[-1]["status"], "success", results[-1])

        self.call(self.hub.runtime.control.command, "land")
        self.wait_for(lambda item: item["state"]["facts"]["in_air"] is False, 20.0,
                      "landed")

        record = self.drone()
        self.assertIsNone(record["last_error"], record["last_error"])
        self.assertFalse(record["stale"]["facts"])
        self.assertTrue(any(event["code"] == "TAKEOFF_COMPLETED"
                            for event in record["events"]), record["events"])


if __name__ == "__main__":
    unittest.main()
