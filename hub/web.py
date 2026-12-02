"""FastAPI/WebSocket adapter around the framework-independent Hub."""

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

from . import contract
from .control import ControlError
from .runtime import HubRuntime

SNAPSHOT_INTERVAL_S = 0.1
# Public JavaScript map key; deployments override it with HUB_AMAP_KEY.
_DEFAULT_AMAP_KEY = "9cfad912233774b8e63d7bb5db45be21"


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

    app = FastAPI(title="Drone LAN Hub", version="2.0", lifespan=lifespan)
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
        amap_key = os.getenv("HUB_AMAP_KEY") or os.getenv("V1_AMAP_KEY", _DEFAULT_AMAP_KEY)
        return JSONResponse({"map": {
            "provider": "amap" if amap_key else "enu_grid",
            "amap_key": amap_key,
        }})

    @app.websocket("/ws/v1")
    async def control_socket(websocket: WebSocket):
        await websocket.accept()
        clients.add(websocket)
        operator_id = "web-%s" % uuid.uuid4()
        await websocket.send_json({"type": "operator_session", "operator_id": operator_id})
        await websocket.send_json({"type": "snapshot", "drones": runtime.control.snapshot()})
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    request = json.loads(raw)
                    response = _handle_browser_request(runtime, operator_id, request)
                except ControlError as exc:
                    response = {"type": "error", "code": str(exc)}
                except (ValueError, TypeError):
                    response = {"type": "error", "code": "BAD_REQUEST"}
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
        raise ControlError("BAD_REQUEST")

    if operation == "acquire":
        pending = runtime.control.grant(operator_id, drone_id)
        return {"type": "pending", "op": operation, "id": pending.request_id}

    if operation == "release":
        pending = runtime.control.revoke(operator_id, drone_id)
        return {"type": "accepted", "op": operation,
                "id": pending.request_id if pending else None}

    if operation == "command":
        action = request.get("action")
        if not isinstance(action, str):
            raise ControlError("BAD_REQUEST")
        params = request.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ControlError("BAD_PARAMS")
        # v2.1: vendor actions may choose their lifecycle; core actions ignore it.
        kind = request.get("kind")
        if kind is not None and kind not in ("discrete", "task"):
            raise ControlError("BAD_PARAMS")
        pending = runtime.control.command(operator_id, drone_id, action, params,
                                          kind=kind)
        return {"type": "pending", "op": operation, "id": pending.request_id,
                "action": action}

    if operation == "velocity":
        axes = {}
        for name in ("forward_m_s", "right_m_s", "up_m_s", "yaw_rate_deg_s"):
            value = request.get(name, 0.0)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise ControlError("BAD_REQUEST")
            axes[name] = float(value)
        runtime.control.velocity(operator_id, drone_id, axes)
        return {"type": "accepted", "op": operation}

    raise ControlError("UNSUPPORTED_OPERATION")


async def _broadcast_snapshots(runtime: HubRuntime, clients: set[WebSocket]) -> None:
    while True:
        if clients:
            payload = {"type": "snapshot", "drones": runtime.control.snapshot()}
            failures = []
            for client in clients:
                try:
                    await asyncio.wait_for(client.send_json(payload), timeout=0.1)
                except Exception:  # slow observers must never block control
                    failures.append(client)
            clients.difference_update(failures)
        await asyncio.sleep(SNAPSHOT_INTERVAL_S)


__all__ = ["create_app", "contract"]
