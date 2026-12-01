"""FastAPI/WebSocket adapter around the framework-independent V1 Hub."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .control import ControlError
from .runtime import HubRuntime

# Project-authorized migration of the JavaScript key from the former control
# console. Deployments may override it with a domain-restricted V1_AMAP_KEY.
_LEGACY_AMAP_KEY = "9cfad912233774b8e63d7bb5db45be21"


def create_app(runtime: HubRuntime | None = None) -> FastAPI:
    runtime = runtime or HubRuntime()
    clients: set[WebSocket] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runtime.start()
        broadcaster = asyncio.create_task(_broadcast_snapshots(runtime, clients))
        try:
            yield
        finally:
            broadcaster.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await broadcaster
            await runtime.stop()

    app = FastAPI(title="Drone V1 LAN Hub", version="1.0", lifespan=lifespan)
    static_root = Path(__file__).with_name("static")
    app.mount("/static", StaticFiles(directory=static_root), name="static")

    @app.get("/")
    async def index():
        return FileResponse(static_root / "index.html")

    @app.get("/api/v1/drones")
    async def drones():
        return JSONResponse({"drones": runtime.control.snapshot()})

    @app.get("/api/v1/config")
    async def frontend_config():
        """Public browser configuration; V1 control secrets never appear here."""
        amap_key = os.getenv("V1_AMAP_KEY", _LEGACY_AMAP_KEY)
        return JSONResponse({
            "map": {
                "provider": "amap" if amap_key else "enu_grid",
                # JavaScript map keys are necessarily visible to browsers.
                "amap_key": amap_key,
            }
        })

    @app.websocket("/ws/v1")
    async def control_socket(websocket: WebSocket):
        await websocket.accept()
        clients.add(websocket)
        operator_id = f"web-{uuid.uuid4()}"
        await websocket.send_json({"type": "operator_session", "operator_id": operator_id})
        await websocket.send_json({"type": "snapshot", "drones": runtime.control.snapshot()})
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    request = json.loads(raw)
                    response = _handle_browser_request(runtime, operator_id, request)
                except (ValueError, TypeError, ControlError) as exc:
                    response = {"type": "error", "code": str(exc)}
                await websocket.send_json(response)
        except WebSocketDisconnect:
            pass
        finally:
            runtime.control.operator_disconnected(operator_id)
            clients.discard(websocket)

    return app


def _handle_browser_request(runtime: HubRuntime, operator_id: str, request: dict) -> dict:
    operation, drone_id = request.get("op"), request.get("drone_id")
    if not isinstance(operation, str) or not isinstance(drone_id, str):
        raise ValueError("BAD_REQUEST")
    if operation == "acquire":
        pending = runtime.control.acquire(operator_id, drone_id)
    elif operation == "release":
        pending = runtime.control.release(operator_id, drone_id)
        return {"type": "accepted", "op": operation, "sequence": pending.sequence if pending else None}
    elif operation == "action":
        action = request.get("action")
        if not isinstance(action, str):
            raise ValueError("BAD_REQUEST")
        parameters = {"relative_altitude_m": request["relative_altitude_m"]} if action == "takeoff" and "relative_altitude_m" in request else {}
        pending = runtime.control.action(operator_id, drone_id, action, **parameters)
    elif operation == "velocity":
        axes = {name: request.get(name) for name in ("forward_m_s", "right_m_s", "up_m_s", "yaw_clockwise_rad_s")}
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in axes.values()):
            raise ValueError("BAD_REQUEST")
        runtime.control.velocity(operator_id, drone_id, **axes)
        return {"type": "accepted", "op": operation}
    else:
        raise ValueError("UNSUPPORTED_OPERATION")
    return {"type": "pending", "op": operation, "sequence": pending.sequence}


async def _broadcast_snapshots(runtime: HubRuntime, clients: set[WebSocket]) -> None:
    while True:
        if clients:
            payload = {"type": "snapshot", "drones": runtime.control.snapshot()}
            failures = []
            for client in clients:
                try:
                    await asyncio.wait_for(client.send_json(payload), timeout=0.1)
                except Exception:  # slow observers are never allowed to block control
                    failures.append(client)
            clients.difference_update(failures)
        await asyncio.sleep(0.1)  # 10 Hz, matching the telemetry rate the UI renders
