"""WebSocket channel to laptops: /ws/agent (header `Authorization: Device <token>` or ?token=)."""

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.api.agent import agent_state
from app.api.deps import device_from_token
from app.core.db import session_factory, utcnow
from app.core.runtime_config import RuntimeConfig
from app.models import Device, DeviceState, Employee
from app.services.realtime import hub

log = logging.getLogger(__name__)
router = APIRouter()


class WsConnection:
    def __init__(self, ws: WebSocket, device_id: int):
        self.ws = ws
        self.device_id = device_id
        self._lock = asyncio.Lock()

    async def send_json(self, data: Any) -> None:
        async with self._lock:
            await self.ws.send_json(data)


def _jsonable(d: dict) -> dict:
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in d.items()}


@router.websocket("/ws/agent")
async def agent_ws(ws: WebSocket):
    auth = ws.headers.get("authorization", "")
    token = auth.removeprefix("Device ").strip() if auth.startswith("Device ") else ws.query_params.get("token", "")
    async with session_factory()() as db:
        try:
            device = await device_from_token(db, token)
        except HTTPException:
            await ws.close(code=4401)
            return
        hello = _jsonable(await agent_state(db, device))
        device.last_seen_at = utcnow()
        await db.commit()
        device_id = device.id

    await ws.accept()
    conn = WsConnection(ws, device_id)
    hub.register(conn)
    pings = 0
    try:
        await conn.send_json({"type": "hello", **hello})
        while True:
            msg = await ws.receive_json()
            if msg.get("type") == "ping":
                pings += 1
            if msg.get("type") == "ping" and pings % 4 == 0:  # revoked laptops are cut off within ~2 min
                async with session_factory()() as db:
                    revoked = await db.scalar(select(Device.revoked_at).where(Device.id == device_id))
                if revoked is not None:
                    # Never left on a lock screen that nobody can open any more
                    await conn.send_json({"type": "state.changed", "state": DeviceState.OFF_DUTY, "at": utcnow().isoformat()})
                    await ws.close(code=4401)
                    break
            if msg.get("type") == "ping":
                await conn.send_json({"type": "pong", "server_time": utcnow().isoformat()})
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        log.info("WebSocket for device %s closed with error", device_id, exc_info=True)
    finally:
        hub.unregister(conn)


async def push_config_to_local_agents(rc: RuntimeConfig) -> None:
    """Config file changed: send each connected laptop its effective config."""
    conns = hub.local_connections()
    if not conns:
        return
    async with session_factory()() as db:
        for conn in conns:
            device = await db.get(Device, conn.device_id)
            if device is None:
                continue
            emp = await db.get(Employee, device.employee_id)
            cfg = rc.effective(emp.department, emp.crm_employee_id)
            try:
                await conn.send_json({"type": "config.updated", "config": cfg.agent_payload(), "config_version": rc.version})
            except Exception:  # noqa: BLE001
                hub.unregister(conn)
