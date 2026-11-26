"""Push messages to connected laptop agents.

Each API worker keeps its own WebSocket connections. Messages are published
through Redis pub/sub (when REDIS_URL is set) so that the scheduler process and
every API worker can reach every laptop. Without Redis, delivery is in-process.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from typing import Any, Protocol

log = logging.getLogger(__name__)

CHANNEL = "monitoring:device"


class AgentConnection(Protocol):
    device_id: int

    async def send_json(self, data: Any) -> None: ...


class Hub:
    def __init__(self) -> None:
        self._conns: dict[int, set[AgentConnection]] = defaultdict(set)
        self._redis = None
        self._listener: asyncio.Task | None = None

    # ---- connections in this process ---------------------------------------
    def register(self, conn: AgentConnection) -> None:
        self._conns[conn.device_id].add(conn)

    def unregister(self, conn: AgentConnection) -> None:
        conns = self._conns.get(conn.device_id)
        if conns:
            conns.discard(conn)
            if not conns:
                self._conns.pop(conn.device_id, None)

    def local_connections(self) -> list[AgentConnection]:
        return [c for conns in self._conns.values() for c in conns]

    def is_connected(self, device_id: int) -> bool:
        return bool(self._conns.get(device_id))

    async def _deliver_local(self, device_id: int, message: dict[str, Any]) -> None:
        for conn in list(self._conns.get(device_id, ())):
            try:
                await conn.send_json(message)
            except Exception:  # noqa: BLE001
                log.info("Dropping dead connection for device %s", device_id)
                self.unregister(conn)

    # ---- publishing ----------------------------------------------------------
    async def send(self, device_id: int, message: dict[str, Any]) -> None:
        if self._redis is not None:
            await self._redis.publish(CHANNEL, json.dumps({"device_id": device_id, "message": message}))
        else:
            await self._deliver_local(device_id, message)

    # ---- redis ---------------------------------------------------------------
    async def start(self, redis_url: str | None, listen: bool = True) -> None:
        if not redis_url:
            return
        from redis import asyncio as aioredis

        self._redis = aioredis.from_url(redis_url, decode_responses=True)
        if listen:
            self._listener = asyncio.create_task(self._listen())

    async def _listen(self) -> None:
        assert self._redis is not None
        while True:
            try:
                pubsub = self._redis.pubsub()
                await pubsub.subscribe(CHANNEL)
                async for item in pubsub.listen():
                    if item.get("type") != "message":
                        continue
                    payload = json.loads(item["data"])
                    await self._deliver_local(int(payload["device_id"]), payload["message"])
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Redis listener failed; retrying in 2 s")
                await asyncio.sleep(2)

    async def stop(self) -> None:
        if self._listener:
            self._listener.cancel()
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None


hub = Hub()
