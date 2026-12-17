"""Live updates: Postgres NOTIFY -> one listener per API process -> many SSE clients.

Messages are *hints* ("incident X changed"), never data. The client refetches through the
normal authorised API, so a lost, repeated or reordered message can't corrupt its state.
"""

import asyncio
import contextlib
import json
import uuid
from collections import defaultdict
from typing import Any

import asyncpg
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import raw_dsn

CHANNEL = "sentinel_events"
RESYNC = {"type": "resync"}
log = structlog.get_logger()


async def publish(
    db: AsyncSession, tenant_id: uuid.UUID, kind: str, incident_id: uuid.UUID | None = None
) -> None:
    """Delivered only if the surrounding transaction commits."""
    body = {"t": str(tenant_id), "type": kind, "incident_id": str(incident_id or "") or None}
    await db.execute(
        text("SELECT pg_notify(:c, :b)"), {"c": CHANNEL, "b": json.dumps(body, sort_keys=True)}
    )


class Broker:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="event-listener")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    @contextlib.contextmanager
    def subscribe(self, tenant_id: uuid.UUID) -> Any:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subs[str(tenant_id)].add(queue)
        try:
            yield queue
        finally:
            self._subs[str(tenant_id)].discard(queue)
            if not self._subs[str(tenant_id)]:
                del self._subs[str(tenant_id)]

    @staticmethod
    def _offer(queue: asyncio.Queue[dict[str, Any]], message: dict[str, Any]) -> None:
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            # Slow client: drop its backlog and tell it to refetch everything once.
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(RESYNC)

    def _on_notify(self, _c: Any, _pid: int, _channel: str, payload: object) -> None:
        body = json.loads(str(payload))
        for queue in self._subs.get(body.pop("t"), ()):
            self._offer(queue, body)

    async def _run(self) -> None:
        while True:
            conn: asyncpg.Connection[Any] | None = None
            try:
                conn = await asyncpg.connect(raw_dsn())
                await conn.add_listener(CHANNEL, self._on_notify)
                # Anything sent while we were disconnected is gone, so everyone refetches.
                for queues in self._subs.values():
                    for queue in queues:
                        self._offer(queue, RESYNC)
                while not conn.is_closed():
                    await asyncio.sleep(5)
                    await conn.execute("SELECT 1")
            except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as exc:
                log.warning("event_listener_reconnecting", error=str(exc))
            finally:
                if conn and not conn.is_closed():
                    conn.terminate()
            await asyncio.sleep(1)


broker = Broker()
