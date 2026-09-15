from __future__ import annotations

import asyncio
import unittest

from hub_v1.protocol import build_message, parse_datagram
from hub_v1.runtime import HubRuntime


DRONE = "px4-drone-01"
AGENT = "11111111-1111-4111-8111-111111111111"
WINDOW = "33333333-3333-4333-8333-333333333333"
LEASE = "44444444-4444-4444-8444-444444444444"


class FakeAgentProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.transport = None
        self.received: asyncio.Queue[bytes] = asyncio.Queue()

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data, _address) -> None:
        self.received.put_nowait(data)


class UdpRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_udp_registration_and_control_acquire(self) -> None:
        runtime = HubRuntime("127.0.0.1", 0)
        await runtime.start()
        loop = asyncio.get_running_loop()
        agent = FakeAgentProtocol()
        transport, _ = await loop.create_datagram_endpoint(lambda: agent, local_addr=("127.0.0.1", 0))
        hub_address = runtime._transport.get_extra_info("sockname")
        try:
            hello = build_message("hello", DRONE, AGENT, 1, {
                "role": "vehicle_agent", "vehicle": "PX4", "hostname": "fake-agent",
                "capabilities": ["arm", "disarm", "takeoff", "land", "velocity_control_start", "velocity_control_stop", "velocity_body"],
                "limits": {"takeoff_relative_altitude_m": {"min": 0.5, "max": 20.0}, "velocity_body": {"max_forward_m_s": 1.0, "max_right_m_s": 1.0, "max_up_m_s": 1.0, "max_yaw_rate_rad_s": 1.0, "timeout_ms": 300}},
            })
            window = build_message("control_window", DRONE, AGENT, 2, {"window_id": WINDOW, "valid_for_ms": 300})
            agent.transport.sendto(hello, hub_address)
            agent.transport.sendto(window, hub_address)
            await asyncio.sleep(0.05)
            pending = runtime.control.acquire("operator-a", DRONE)
            outbound = parse_datagram(await asyncio.wait_for(agent.received.get(), timeout=1.0))
            self.assertEqual(outbound["type"], "control_acquire")
            result = build_message("command_result", DRONE, AGENT, 3, {
                "request_session_id": runtime.control.session_id, "request_sequence": pending.sequence,
                "status": "accepted", "code": "ACCEPTED", "message": "lease acquired", "lease_id": LEASE,
            })
            agent.transport.sendto(result, hub_address)
            await asyncio.sleep(0.05)
            self.assertEqual(runtime.control.registry.get(DRONE).lease_id, LEASE)
        finally:
            transport.close()
            await runtime.stop()


if __name__ == "__main__":
    unittest.main()
