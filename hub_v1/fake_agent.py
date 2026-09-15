"""Small V1 vehicle-agent simulator for Hub development without PX4/SITL."""

from __future__ import annotations

import argparse
import asyncio
import time

from .protocol import ProtocolError, build_message, new_session_id, parse_datagram


class FakeAgent(asyncio.DatagramProtocol):
    def __init__(self, hub: tuple[str, int], drone_id: str) -> None:
        self.hub, self.drone_id = hub, drone_id
        self.session_id, self.sequence = new_session_id(), 0
        self.transport = None
        self.window_id: str | None = None
        self.lease_id: str | None = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def _send(self, kind: str, data: dict) -> None:
        self.sequence += 1
        self.transport.sendto(build_message(kind, self.drone_id, self.session_id, self.sequence, data), self.hub)

    def datagram_received(self, raw: bytes, address) -> None:
        if address != self.hub:
            return
        try:
            message = parse_datagram(raw)
        except ProtocolError:
            return
        if message["drone_id"] != self.drone_id:
            return
        kind, data = message["type"], message["data"]
        if kind == "heartbeat":
            self._send("heartbeat_response", {"request_session_id": message["session_id"], "request_sequence": message["sequence"], "lease_active": data["lease_id"] == self.lease_id})
        elif kind == "control_acquire":
            self.lease_id = new_session_id()
            self._ack_and_result(message, "accepted", "ACCEPTED", "fake lease acquired", lease_id=self.lease_id)
        elif kind == "control_release":
            self.lease_id = None
            self._ack_and_result(message, "accepted", "ACCEPTED", "fake lease released")
        elif kind == "action":
            self._ack_and_result(message, "accepted", "ACCEPTED", f"fake {data['action']} accepted")

    def _ack_and_result(self, request: dict, status: str, code: str, text: str, **extra) -> None:
        base = {"request_session_id": request["session_id"], "request_sequence": request["sequence"]}
        self._send("command_ack", base)
        self._send("command_result", {**base, "status": status, "code": code, "message": text, **extra})

    async def publish(self) -> None:
        while True:
            self.window_id = new_session_id()
            self._send("control_window", {"window_id": self.window_id, "valid_for_ms": 300})
            self._send("vehicle_state", {
                "sample_timestamp_ms": int(time.time() * 1000), "sample_age_ms": 0,
                "connected": True, "armed": False, "in_air": False, "landed": True,
                "velocity_control_active": False, "velocity_control_ready": False, "failsafe": None,
                "armable": True, "flight_mode": "STANDBY", "status": "connected", "relative_altitude_m": 0.0,
            })
            await asyncio.sleep(0.1)

    async def hello(self) -> None:
        while True:
            self._send("hello", {
                "role": "vehicle_agent", "vehicle": "fake", "hostname": "v1-fake-agent",
                "capabilities": ["arm", "disarm", "takeoff", "land", "velocity_control_start", "velocity_control_stop", "velocity_body"],
                "limits": {"takeoff_relative_altitude_m": {"min": 0.5, "max": 20.0}, "velocity_body": {"max_forward_m_s": 1.0, "max_right_m_s": 1.0, "max_up_m_s": 1.0, "max_yaw_rate_rad_s": 1.0, "timeout_ms": 300}},
            })
            await asyncio.sleep(1.0)


async def _main(host: str, port: int, drone_id: str) -> None:
    loop = asyncio.get_running_loop()
    agent = FakeAgent((host, port), drone_id)
    transport, _ = await loop.create_datagram_endpoint(lambda: agent, local_addr=("0.0.0.0", 0))
    print(f"fake V1 agent {drone_id} → {host}:{port}")
    tasks = [asyncio.create_task(agent.publish()), asyncio.create_task(agent.hello())]
    try:
        await asyncio.gather(*tasks)
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        transport.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hub-host", default="127.0.0.1")
    parser.add_argument("--hub-port", type=int, default=8081)
    parser.add_argument("--drone-id", default="fake-drone-01")
    args = parser.parse_args()
    try:
        asyncio.run(_main(args.hub_host, args.hub_port, args.drone_id))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
