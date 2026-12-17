import json
import uuid
from datetime import datetime
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.correlation import fingerprint
from app.queue import enqueue


class AlertLike(Protocol):
    @property
    def external_id(self) -> str: ...
    @property
    def service(self) -> str: ...
    @property
    def severity(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def occurred_at(self) -> datetime: ...


# One statement with array parameters: one round trip and one cached plan for any batch size.
_INSERT = text("""
    INSERT INTO alerts (id, tenant_id, external_id, service, severity, title, description,
                        labels, fingerprint, occurred_at)
    SELECT id, :tenant_id, external_id, service, severity, title, description,
           labels::jsonb, fingerprint, occurred_at
    FROM unnest(CAST(:id AS uuid[]), CAST(:external_id AS text[]), CAST(:service AS text[]),
                CAST(:severity AS text[]), CAST(:title AS text[]), CAST(:description AS text[]),
                CAST(:labels AS text[]), CAST(:fingerprint AS text[]),
                CAST(:occurred_at AS timestamptz[]))
      AS t(id, external_id, service, severity, title, description, labels, fingerprint, occurred_at)
    ON CONFLICT (tenant_id, external_id) DO NOTHING
    RETURNING id
""")


async def ingest(db: AsyncSession, tenant_id: uuid.UUID, alerts: list[AlertLike]) -> int:
    """Stores new alerts and queues correlation, atomically. Returns how many were new."""
    # A fixed order stops two batches that share ids from deadlocking on the unique index.
    rows = sorted(alerts, key=lambda a: a.external_id)
    result = await db.execute(
        _INSERT,
        {
            "tenant_id": tenant_id,
            "id": [uuid.uuid4() for _ in rows],
            "external_id": [a.external_id for a in rows],
            "service": [a.service for a in rows],
            "severity": [str(a.severity) for a in rows],
            "title": [a.title for a in rows],
            "description": [a.description for a in rows],
            "labels": [json.dumps(getattr(a, "labels", {})) for a in rows],
            "fingerprint": [fingerprint(a.service, a.title) for a in rows],
            "occurred_at": [a.occurred_at for a in rows],
        },
    )
    accepted = len(result.all())
    if accepted:
        # Last, because this locks the tenant's queued job row until we commit.
        await enqueue(
            db, tenant_id=tenant_id, kind="correlate", dedupe_key=f"correlate:{tenant_id}"
        )
    return accepted
