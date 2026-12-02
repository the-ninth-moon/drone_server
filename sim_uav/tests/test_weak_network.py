"""Weak-network tests over real UDP.

The properties are chosen so that *no* particular packet-drop pattern can make
them flaky:

* B207/B302 -- a heartbeat carrying an already-rotated window, arriving late,
  must still renew the lease (the classic window/heartbeat race).
* B404/B401 -- the same request retransmitted four times at 75 ms (exactly what
  a Hub does) must execute once and still answer.
* B802 -- a velocity stream that stops arriving must zero the commanded velocity
  instead of holding the last sample forever.
* one survival test with random loss, which only asserts liveness.

The randomised test uses ``--seed``-style determinism for its RNG, but asserts
only properties that hold for every pattern.
"""

import asyncio
import importlib.util
import threading
import time
import unittest
from pathlib import Path

from sim_uav.agent import SimAgent
from sim_uav.config import from_dict
from sim_uav.runtime import SimRuntime

TOOLS = Path(__file__).resolve().parents[1] / "tools"
_spec = importlib.util.spec_from_file_location("conformance_tool", TOOLS / "conformance.py")
conformance = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(conformance)

RETRANSMIT_INTERVAL_S = 0.075
RETRANSMIT_ATTEMPTS = 4


class Link:
    """Fake hub + agent over real sockets, both optionally impaired."""

    def __init__(self, loss=0.0, latency_ms=0.0, seed=None):
        self.hub = conformance.FakeHub(listen_host="127.0.0.1", listen_port=0,
                                       loss=loss, latency_ms=latency_ms, seed=seed)
        config = from_dict({
            "local_port": 0,
            "hub_host": "127.0.0.1",
            "hub_port": self.hub.port,
            "status_interval_s": 0.0,
            "impairment": {"loss": loss, "latency_ms": latency_ms, "seed": seed},
        })
        self.agent = SimAgent(config)
        self.runtime = SimRuntime(self.agent, config)
        self.thread = threading.Thread(target=lambda: asyncio.run(self.runtime.run()),
                                       daemon=True)
        self.thread.start()
        assert self.runtime.bound_event.wait(5.0), "runtime did not bind"

    def close(self):
        self.runtime.stop()
        self.thread.join(timeout=5.0)
        self.hub.sock.close()

    def grant(self, ttl_ms=3000, timeout=12.0):
        """Grant, re-sending until the verdict survives the link.

        A single datagram each way loses ~36 % of the time at 20 % loss, so the
        liveness test must retry instead of asserting on one attempt: the same id
        makes B401 replay the cached verdict, and a ``WINDOW_EXPIRED`` refusal
        (the only cached answer that can never become success) buys a new id.
        """
        hub = self.hub
        lease = conformance.contract.new_uuid()
        hub.lease_id = lease
        request_id = hub.grant(request_id=None, lease_id=lease, ttl_ms=ttl_ms)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hub.poll(0.1)
            result = hub.results.get(request_id)
            if result is not None:
                if result["code"] != "WINDOW_EXPIRED":
                    return result
                request_id = hub.grant(request_id=None, lease_id=lease, ttl_ms=ttl_ms)
                continue
            hub.send("authority", {
                "id": request_id,
                "op": "grant",
                "operator_id": hub.operator_id,
                "lease_id": lease,
                "lease_ttl_ms": ttl_ms,
                "window_id": hub.fresh_window(),
            })
        raise AssertionError("no grant result for %s within %.0fs" % (request_id, timeout))

    def send_and_wait(self, action, params=None, timeout=30.0, attempts=4):
        """Send once, then retransmit the identical request (B404)."""
        hub = self.hub
        request_id = hub.command(action, params)
        deadline = time.monotonic() + timeout
        sent = 1
        while time.monotonic() < deadline:
            hub.poll(RETRANSMIT_INTERVAL_S)
            if request_id in hub.results:
                return hub.results[request_id]
            if attempts is None or sent < attempts:
                # identical id and payload: the agent must treat this as a retry
                hub.send("command", {
                    "id": request_id,
                    "kind": "task" if action == "goto" else "discrete",
                    "action": action,
                    "params": params if params is not None else {},
                    "window_id": hub.fresh_window(),
                    "lease_id": hub.lease_id,
                })
                sent += 1
        raise AssertionError("no result for %s within %.0fs" % (request_id, timeout))


class WindowHeartbeatRace(unittest.TestCase):
    def setUp(self):
        self.link = Link(loss=0.0, latency_ms=40.0, seed=3)

    def tearDown(self):
        self.link.close()

    def test_stale_window_heartbeat_still_renews(self):
        hub = self.link.hub
        hub.wait_hello(15.0)
        result = self.link.grant(ttl_ms=3000)
        self.assertEqual(result["status"], "success", result)

        hub.heartbeat_enabled = False
        # Six seconds: twice the lease TTL, with a window id that has certainly
        # rotated away and a 40 ms one-way delay.
        for _ in range(6):
            hub.heartbeat(window_id=conformance.contract.new_uuid())
            hub.poll(1.0)
        self.assertTrue(self.link.agent.lease.valid(time.monotonic()),
                        "a heartbeat with a stale window must still renew (B207)")
        self.assertNotIn("AUTHORITY_LOST", hub.event_codes())

        request_id = hub.command("arm")
        hub.wait(lambda: request_id in hub.results, 8.0, "arm result")
        self.assertEqual(hub.results[request_id]["status"], "success", hub.results[request_id])


class Retransmission(unittest.TestCase):
    def setUp(self):
        self.link = Link()

    def tearDown(self):
        self.link.close()

    def test_four_retransmissions_execute_once(self):
        hub = self.link.hub
        hub.wait_hello(15.0)
        self.assertEqual(self.link.grant()["status"], "success")

        physics = self.link.agent.physics
        calls = []
        original = physics.arm
        physics.arm = lambda: (calls.append(1), original())[1]

        result = self.link.send_and_wait("arm")
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(len(calls), 1, "retransmission executed the command twice")

    def test_stale_velocity_is_zeroed(self):
        hub = self.link.hub
        hub.wait_hello(15.0)
        self.assertEqual(self.link.grant(ttl_ms=8000)["status"], "success")
        self.assertEqual(self.link.send_and_wait("arm")["status"], "success")
        self.assertEqual(self.link.send_and_wait("takeoff",
                                                 {"relative_altitude_m": 2.0})["status"],
                         "success")
        hub.wait(lambda: hub.facts().get("control", {}).get("ready") is True, 15.0, "ready")
        self.assertEqual(self.link.send_and_wait("velocity", {"op": "start"})["status"],
                         "success")

        for _ in range(10):
            hub.velocity(forward=1.5)
            hub.poll(0.1)
        self.assertGreater(hub.speed(), 0.3, "vehicle should be moving")

        hub.poll(1.8)
        self.assertLess(hub.speed(), 0.2,
                        "stale velocity samples kept the vehicle moving (B802)")


class RandomLoss(unittest.TestCase):
    """Only liveness: any drop pattern must leave the agent responsive."""

    def setUp(self):
        self.link = Link(loss=0.2, latency_ms=15.0, seed=17)

    def tearDown(self):
        self.link.close()

    def test_agent_stays_responsive_under_loss(self):
        hub = self.link.hub
        hub.wait_hello(20.0)
        hub.poll(4.0)
        self.assertLess(time.monotonic() - hub.state_at, 1.0,
                        "state stream stopped under 20 % loss")
        self.assertEqual(self.link.grant(ttl_ms=8000)["status"], "success")
        self.assertEqual(self.link.send_and_wait("arm", attempts=None)["status"], "success")


if __name__ == "__main__":
    unittest.main()
