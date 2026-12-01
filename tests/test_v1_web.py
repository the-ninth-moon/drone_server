from __future__ import annotations

import asyncio
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from hub_v1.protocol import build_message, parse_datagram
from hub_v1.runtime import HubRuntime
from hub_v1.web import _handle_browser_request, create_app


def agent_message(kind: str, sequence: int, data: dict) -> dict:
    return parse_datagram(build_message(kind, "px4-drone-01", "11111111-1111-4111-8111-111111111111", sequence, data))


class WebAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runtime = HubRuntime(port=0)
        address = ("127.0.0.1", 43000)
        self.runtime.control.receive_agent(agent_message("hello", 1, {
            "role": "vehicle_agent", "vehicle": "PX4", "hostname": "fake-agent",
            "capabilities": ["arm", "disarm", "takeoff", "land", "velocity_control_start", "velocity_control_stop", "velocity_body"],
            "limits": {"takeoff_relative_altitude_m": {"min": 0.5, "max": 20.0}, "velocity_body": {"max_forward_m_s": 1.0, "max_right_m_s": 1.0, "max_up_m_s": 1.0, "max_yaw_rate_rad_s": 1.0, "timeout_ms": 300}},
        }), address)
        self.runtime.control.receive_agent(agent_message("control_window", 2, {"window_id": "33333333-3333-4333-8333-333333333333", "valid_for_ms": 300}), address)

    def test_web_adapter_exposes_snapshot_route_and_operator_lifecycle(self) -> None:
        app = create_app(self.runtime)
        routes = {route.path for route in app.routes}
        self.assertIn("/api/v1/drones", routes)
        self.assertIn("/api/v1/config", routes)
        self.assertIn("/static", routes)
        response = _handle_browser_request(self.runtime, "web-test", {"op": "acquire", "drone_id": "px4-drone-01"})
        self.assertEqual(response["type"], "pending")
        record = self.runtime.control.registry.get("px4-drone-01")
        self.assertIsNotNone(record.controller_operator_id)
        self.assertFalse(self.runtime.control.snapshot()[0]["control_lease_active"])
        self.runtime.control.operator_disconnected("web-test")
        self.assertIsNone(self.runtime.control.registry.get("px4-drone-01").controller_operator_id)

    def test_dashboard_assets_use_v1_and_map_configuration(self) -> None:
        app = create_app(self.runtime)
        endpoint = next(route.endpoint for route in app.routes if route.path == "/api/v1/config")
        with patch.dict(os.environ, {"V1_AMAP_KEY": "test-amap-key"}):
            response = asyncio.run(endpoint())
        self.assertEqual(json.loads(response.body)["map"], {"provider": "amap", "amap_key": "test-amap-key"})
        with patch.dict(os.environ, {}, clear=True):
            fallback_response = asyncio.run(endpoint())
        self.assertEqual(json.loads(fallback_response.body)["map"]["provider"], "amap")

        static_root = Path(__file__).resolve().parents[1] / "hub_v1" / "static"
        app_js = (static_root / "app.js").read_text(encoding="utf-8")
        index_html = (static_root / "index.html").read_text(encoding="utf-8")
        self.assertIn("/ws/v1", app_js)
        self.assertIn("drone-marker", app_js)
        self.assertIn("setZoomAndCenter", app_js)
        self.assertIn("飞行轨迹 / 地图", index_html)
        # V1 does not carry a reboot action: maintenance stays on the onboard channel.
        self.assertNotIn('data-action="reboot"', index_html)
        self.assertNotIn("reboot", app_js)
        self.assertNotIn("reboot", index_html)


if __name__ == "__main__":
    unittest.main()
