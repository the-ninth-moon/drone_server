#!/usr/bin/env python3
"""Lan smoke test: drive a live Hub through the same WebSocket the UI uses.

    python3 tools/lan_smoke.py --url http://127.0.0.1:8080 --drone-id sim-drone-01

It exercises the full chain 网页 -> Hub -> UDP -> agent -> 状态回流, and is the
operator-side acceptance check after a deployment.  Requires `websockets`.
"""
import argparse
import asyncio
import json
import sys
import time
import urllib.parse

import websockets

TIMEOUT = 40.0


class Operator:
    def __init__(self, url, drone_id):
        parsed = urllib.parse.urlparse(url)
        scheme = "wss" if parsed.scheme == "https" else "ws"
        self.ws_url = "%s://%s/ws/v1" % (scheme, parsed.netloc)
        self.drone_id = drone_id
        self.operator_id = None
        self.drones = []
        self.ws = None

    async def __aenter__(self):
        self.ws = await websockets.connect(self.ws_url, max_size=2 ** 22)
        session = json.loads(await self.ws.recv())
        assert session["type"] == "operator_session", session
        self.operator_id = session["operator_id"]
        snapshot = json.loads(await self.ws.recv())
        assert snapshot["type"] == "snapshot", snapshot
        self.drones = snapshot["drones"]
        return self

    async def __aexit__(self, *exc):
        await self.ws.close()

    # -- transport ------------------------------------------------------

    def drone(self):
        for item in self.drones:
            if item["drone_id"] == self.drone_id:
                return item
        return None

    def facts(self):
        drone = self.drone() or {}
        return (drone.get("state") or {}).get("facts", {})

    def pose(self):
        drone = self.drone() or {}
        return (drone.get("state") or {}).get("pose", {})

    async def pump(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            await self.read_once()

    async def read_once(self):
        raw = await asyncio.wait_for(self.ws.recv(), timeout=2.0)
        message = json.loads(raw)
        if message["type"] == "snapshot":
            self.drones = message["drones"]
        return message

    async def send(self, payload):
        await self.ws.send(json.dumps(payload))

    async def wait(self, predicate, timeout=TIMEOUT, what="condition"):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                await self.read_once()
            except asyncio.TimeoutError:
                continue
            if predicate(self):
                return True
        raise AssertionError("timed out waiting for %s" % what)

    # -- operations -----------------------------------------------------

    async def request(self, payload, what):
        await self.send(payload)
        end = time.monotonic() + 10.0
        while time.monotonic() < end:
            message = await asyncio.wait_for(self.ws.recv(), timeout=5.0)
            data = json.loads(message)
            if data["type"] == "snapshot":
                self.drones = data["drones"]
            elif data["type"] == "error":
                raise AssertionError("%s refused: %s" % (what, data["code"]))
            elif data["type"] == "pending":
                return data.get("id")
            elif data["type"] == "accepted":
                return None
        raise AssertionError("%s got no acknowledgement" % what)

    async def acquire(self):
        await self.request({"op": "acquire", "drone_id": self.drone_id}, "acquire")
        await self.wait(lambda s: bool(s.drone() and s.drone()["lease_active"]),
                        what="lease")

    async def command(self, action, params=None):
        return await self.request({"op": "command", "drone_id": self.drone_id,
                                   "action": action, "params": params or {}},
                                  action)

    async def velocity(self, forward=0.0, right=0.0, up=0.0, yaw_rate=0.0):
        await self.send({"op": "velocity", "drone_id": self.drone_id,
                         "forward_m_s": forward, "right_m_s": right,
                         "up_m_s": up, "yaw_rate_deg_s": yaw_rate})


def report(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text))
    return ok


async def run(url, drone_id):
    async with Operator(url, drone_id) as op:
        await op.wait(lambda s: bool(s.drone() and s.drone()["online"]),
                      what="agent hello")
        drone = op.drone()
        report(True, "agent 上线：%s %s" % (drone["vehicle"]["model"],
                                            drone["vehicle"]["firmware"]))
        await op.wait(lambda s: bool(s.drone().get("state")), what="first state")
        report(True, "state 已到达，机身状态 %s" % op.facts().get("mode"))

        await op.acquire()
        report(True, "取得控制权，lease 生效")

        await op.command("arm")
        await op.wait(lambda s: s.facts().get("armed") is True, what="armed")
        report(True, "已解锁")

        await op.command("takeoff", {"relative_altitude_m": 2.5})
        await op.wait(lambda s: s.facts().get("in_air") is True, what="airborne")
        await op.wait(lambda s: s.facts().get("control", {}).get("ready") is True,
                      what="velocity ready")
        report(True, "起飞到 %.1f m，速度通道就绪" % (op.facts().get("relative_altitude_m") or 0))

        await op.command("velocity", {"op": "start"})
        await op.wait(lambda s: s.facts().get("control", {}).get("active") is True,
                      what="velocity channel")
        start = op.pose().get("position_enu_m") or {}
        for _ in range(8):
            await op.velocity(forward=1.0)
            await op.pump(0.1)
        await op.velocity(forward=0.0)
        await op.command("velocity", {"op": "stop"})
        await op.pump(0.5)
        moved = op.pose().get("position_enu_m") or {}
        distance = abs((moved.get("north") or 0) - (start.get("north") or 0)) + \
            abs((moved.get("east") or 0) - (start.get("east") or 0))
        report(distance > 0.2, "速度控制有效，移动 %.2f m" % distance)

        target = {"frame": "enu",
                  "east_m": (moved.get("east") or 0) + 5.0,
                  "north_m": (moved.get("north") or 0) + 2.0,
                  "up_m": 2.5}
        await op.command("goto", {"position": target, "speed_m_s": 2.0})
        await op.wait(lambda s: bool(s.drone().get("task")), what="task started")
        task = op.drone()["task"]
        report(True, "goto 任务开始：%s %s %s%%" % (task["action"], task["phase"],
                                                   round(task["percent"])))
        await op.wait(lambda s: s.drone().get("task") is None, timeout=40.0,
                      what="task finished")
        results = [r for r in op.drone()["results"] if r["action"] == "goto"]
        report(bool(results) and results[-1]["status"] == "success",
               "goto 结束：%s" % (results[-1] if results else "无结果"))

        await op.command("land")
        await op.wait(lambda s: s.facts().get("in_air") is False, what="landed")
        report(True, "已降落")

        await op.send({"op": "release", "drone_id": op.drone_id})
        await op.wait(lambda s: s.drone()["lease_active"] is False, what="lease released")
        report(True, "控制权已释放")
        return op.drone().get("last_error")


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="Hub base URL")
    parser.add_argument("--drone-id", required=True, help="vehicle to fly")
    args = parser.parse_args(argv)
    try:
        last_error = asyncio.run(run(args.url, args.drone_id))
    except (AssertionError, asyncio.TimeoutError, OSError) as exc:
        print("FAIL  %s" % exc)
        return 1
    if last_error:
        print("note: agent reported %s: %s" % (last_error["code"], last_error["message"]))
    print("\nclosed loop OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
