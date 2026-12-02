"""Browser adapter: routes, operator requests and the served v2 assets."""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from hub import contract
from hub.control import ControlError
from hub.runtime import HubRuntime
from hub.web import _handle_browser_request, create_app
from tests.test_hub_control import DRONE, Harness

STATIC = Path(__file__).resolve().parents[1] / "hub" / "static"


class Routes(unittest.TestCase):
    def test_routes_and_map_config(self):
        app = create_app(HubRuntime("127.0.0.1", 0))
        routes = {route.path for route in app.routes}
        for path in ("/", "/api/v1/drones", "/api/v1/config", "/static", "/ws/v1"):
            self.assertIn(path, routes)
        endpoint = next(route.endpoint for route in app.routes
                        if route.path == "/api/v1/config")
        with patch.dict(os.environ, {"HUB_AMAP_KEY": "test-key"}, clear=False):
            response = asyncio.run(endpoint())
        self.assertEqual(json.loads(response.body)["map"],
                         {"provider": "amap", "amap_key": "test-key"})

    def test_legacy_key_environment_variable_still_works(self):
        app = create_app(HubRuntime("127.0.0.1", 0))
        endpoint = next(route.endpoint for route in app.routes
                        if route.path == "/api/v1/config")
        with patch.dict(os.environ, {"V1_AMAP_KEY": "legacy"}, clear=True):
            response = asyncio.run(endpoint())
        self.assertEqual(json.loads(response.body)["map"]["amap_key"], "legacy")


class OperatorRequests(unittest.TestCase):
    def setUp(self):
        self.hub = Harness()
        self.hub.connect()
        self.runtime = HubRuntime("127.0.0.1", 0)
        self.runtime.control = self.hub.control

    def request(self, payload, operator="web-1"):
        return _handle_browser_request(self.runtime, operator, payload)

    def test_acquire_returns_pending_and_optimistically_assigns(self):
        response = self.request({"op": "acquire", "drone_id": DRONE})
        self.assertEqual(response["type"], "pending")
        self.assertTrue(response["id"].startswith("a-"))
        self.assertEqual(self.hub.snapshot()["operator_id"], "web-1")

    def test_unknown_drone_is_offline(self):
        with self.assertRaises(ControlError) as caught:
            self.request({"op": "acquire", "drone_id": "ghost-01"})
        self.assertEqual(str(caught.exception), "DRONE_OFFLINE")

    def test_command_requires_the_lease(self):
        with self.assertRaises(ControlError) as caught:
            self.request({"op": "command", "drone_id": DRONE, "action": "arm"})
        self.assertEqual(str(caught.exception), "NOT_CONTROLLER")

    def test_goto_is_forwarded_as_a_task(self):
        self.hub.acquire("web-1")
        response = self.request({"op": "command", "drone_id": DRONE,
                                 "action": "goto",
                                 "params": {"position": {"frame": "enu", "east_m": 5.0,
                                                         "north_m": 0.0, "up_m": 2.0}}})
        self.assertEqual(response["type"], "pending")
        self.assertEqual(response["action"], "goto")
        self.assertEqual(self.hub.last("command")["data"]["kind"], "task")

    def test_velocity_rejects_non_numeric_axes(self):
        self.hub.acquire("web-1")
        with self.assertRaises(ControlError):
            self.request({"op": "velocity", "drone_id": DRONE,
                          "forward_m_s": "fast"})

    def test_unknown_operation(self):
        with self.assertRaises(ControlError) as caught:
            self.request({"op": "reboot", "drone_id": DRONE})
        self.assertEqual(str(caught.exception), "UNSUPPORTED_OPERATION")


class Websocket(unittest.TestCase):
    def test_operator_session_and_snapshot_are_pushed(self):
        app = create_app(HubRuntime("127.0.0.1", 0))
        with TestClient(app) as client:
            with client.websocket_connect("/ws/v1") as websocket:
                session = websocket.receive_json()
                self.assertEqual(session["type"], "operator_session")
                self.assertTrue(session["operator_id"].startswith("web-"))
                snapshot = websocket.receive_json()
                self.assertEqual(snapshot["type"], "snapshot")
                self.assertIsInstance(snapshot["drones"], list)

                websocket.send_json({"op": "acquire", "drone_id": "ghost-01"})
                error = websocket.receive_json()
                self.assertEqual(error, {"type": "error", "code": "DRONE_OFFLINE"})


class VendorCommandsOverWebSocket(unittest.TestCase):
    """v2.1: a declared x- action travels through the same operator endpoint."""

    def setUp(self):
        from tests.test_hub_control import capabilities_with, hello_data, state_data
        self.hub = Harness()
        self.hub.feed("hello", hello_data(
            capabilities=capabilities_with(**{"x-gimbal": {}})))
        self.hub.feed("window", {"window_id": contract.new_uuid(), "valid_for_ms": 300})
        self.hub.feed("state", state_data())
        self.hub.acquire("web-1")
        self.runtime = HubRuntime("127.0.0.1", 0)
        self.runtime.control = self.hub.control

    def test_kind_is_forwarded_for_vendor_actions(self):
        response = _handle_browser_request(self.runtime, "web-1", {
            "op": "command", "drone_id": DRONE, "action": "x-gimbal",
            "params": {"pitch_deg": -5.0}, "kind": "task"})
        self.assertEqual(response["type"], "pending")
        self.assertEqual(response["action"], "x-gimbal")
        self.assertEqual(self.hub.last("command")["data"]["kind"], "task")

    def test_unknown_kind_is_rejected(self):
        with self.assertRaises(ControlError) as caught:
            _handle_browser_request(self.runtime, "web-1", {
                "op": "command", "drone_id": DRONE, "action": "x-gimbal",
                "params": {}, "kind": "stream"})
        self.assertEqual(str(caught.exception), "BAD_PARAMS")


class ServedAssets(unittest.TestCase):
    def test_dashboard_is_v2(self):
        index = (STATIC / "index.html").read_text(encoding="utf-8")
        app_js = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("UDP CONTROL PROTOCOL V2.1", index)
        self.assertIn("任务 · GOTO", index)
        self.assertIn('id="abort"', index)
        self.assertIn("yaw_rate_deg_s", index)

        self.assertIn("/ws/v1", app_js)
        self.assertIn("drone-marker", app_js)
        self.assertIn("setZoomAndCenter", app_js)
        self.assertIn("state.pose", app_js.replace("?.", "."))
        self.assertIn("taskTarget", app_js)
        self.assertIn('frame: "enu"', app_js)
        # v2 dropped reboot from the protocol; maintenance is out of band.
        self.assertNotIn("reboot", index)
        self.assertNotIn("reboot", app_js)
        # No rad/s on the wire any more (B-unit in contract §10).
        self.assertNotIn("yaw_clockwise_rad_s", index + app_js)

    def test_every_element_the_script_looks_up_exists(self):
        import re
        index = (STATIC / "index.html").read_text(encoding="utf-8")
        app_js = (STATIC / "app.js").read_text(encoding="utf-8")
        ids = set(re.findall(r'querySelector\("#([A-Za-z0-9_-]+)"\)', app_js))
        self.assertTrue(ids)
        missing = sorted(item for item in ids if 'id="%s"' % item not in index)
        self.assertEqual(missing, [], "app.js queries elements missing from index.html")


if __name__ == "__main__":
    unittest.main()
