"""A small durable job queue on Postgres.

Delivery is at-least-once, so handlers must be idempotent.

* enqueue() runs in the caller's transaction: the job exists if and only if the data it
  refers to was committed (no dual-write problem).
* claim() uses FOR UPDATE SKIP LOCKED so workers never block each other.
* A claimed job holds a lease. If the worker dies, the lease lapses and another worker
  takes the job. `attempts` doubles as a fencing token: a worker that lost its lease
  cannot mark the job finished.
"""

import random
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

MAX_ATTEMPTS = 5
CHANNEL = "sentinel_jobs"


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    id: int
    tenant_id: uuid.UUID
    kind: str
    payload: dict[str, Any]
    attempts: int


# DO UPDATE, not DO NOTHING. DO UPDATE locks the existing queued row until we commit, so a
# worker cannot claim and finish that job before our rows are visible. With DO NOTHING those
# rows would be stranded. (tests/test_queue.py::test_enqueue_blocks_claim_until_commit)
_ENQUEUE = text("""
    INSERT INTO jobs (tenant_id, kind, dedupe_key, payload, run_at)
    VALUES (:tenant_id, :kind, :dedupe_key, :payload, now() + make_interval(secs => :delay))
    ON CONFLICT (dedupe_key) WHERE status = 'queued'
    DO UPDATE SET run_at = LEAST(jobs.run_at, excluded.run_at)
    RETURNING (xmax = 0) AS inserted
""").bindparams(bindparam("payload", type_=JSONB))

_CLAIM_SQL = """
    UPDATE jobs SET status = 'running', attempts = attempts + 1,
                    locked_until = now() + make_interval(secs => :lease)
    WHERE id = (
        SELECT id FROM jobs
        WHERE (status IN ('queued', 'retrying') AND run_at <= now())
           OR (status = 'running' AND locked_until < now())
        ORDER BY run_at
        LIMIT 1
        FOR UPDATE {wait}
    )
    RETURNING id, tenant_id, kind, payload, attempts
"""
_CLAIM_FREE = text(_CLAIM_SQL.format(wait="SKIP LOCKED"))
_CLAIM_WAIT = text(_CLAIM_SQL.format(wait=""))
_ANY_READY = text(
    "SELECT EXISTS (SELECT FROM jobs WHERE status IN ('queued', 'retrying') AND run_at <= now())"
)


async def enqueue(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    kind: str,
    dedupe_key: str,
    payload: dict[str, Any] | None = None,
    delay: float = 0,
) -> bool:
    """Returns True if a new job was created, False if one was already waiting."""
    inserted = (
        await db.execute(
            _ENQUEUE,
            {
                "tenant_id": tenant_id,
                "kind": kind,
                "dedupe_key": dedupe_key,
                "payload": payload or {},
                "delay": delay,
            },
        )
    ).scalar_one()
    # Commits that NOTIFY serialise on a database-wide lock, so only wake workers when there
    # is something new. Under a flood nearly every call takes the silent path.
    if inserted and delay == 0:
        await db.execute(text("SELECT pg_notify(:c, '')"), {"c": CHANNEL})
    return bool(inserted)


async def claim(db: AsyncSession, lease_seconds: int) -> ClaimedJob | None:
    """Takes the oldest free job without ever waiting."""
    row = (await db.execute(_CLAIM_FREE, {"lease": lease_seconds})).one_or_none()
    return ClaimedJob(*row) if row else None


async def claim_contended(db: AsyncSession, lease_seconds: int) -> ClaimedJob | None:
    """For when claim() found nothing although a job is ready.

    During a flood, producers keep locking the one queued job they all coalesce into, so
    SKIP LOCKED passes over it again and again. Waiting in line for the lock gets it within a
    few milliseconds. If another worker wins instead, the row no longer matches and we get None.
    """
    if not (await db.execute(_ANY_READY)).scalar_one():
        return None
    await db.execute(text("SET LOCAL lock_timeout = '2s'"))
    row = (await db.execute(_CLAIM_WAIT, {"lease": lease_seconds})).one_or_none()
    return ClaimedJob(*row) if row else None


async def heartbeat(db: AsyncSession, job: ClaimedJob, lease_seconds: int) -> bool:
    """Extends the lease. False means another worker has taken over."""
    result = await db.execute(
        text("""UPDATE jobs SET locked_until = now() + make_interval(secs => :lease)
                WHERE id = :id AND attempts = :attempts AND status = 'running' RETURNING id"""),
        {"id": job.id, "attempts": job.attempts, "lease": lease_seconds},
    )
    return result.one_or_none() is not None


async def complete(db: AsyncSession, job: ClaimedJob) -> bool:
    result = await db.execute(
        text("""UPDATE jobs SET status = 'done', finished_at = now(), locked_until = NULL
                WHERE id = :id AND attempts = :attempts AND status = 'running' RETURNING id"""),
        {"id": job.id, "attempts": job.attempts},
    )
    return result.one_or_none() is not None


def backoff_seconds(attempts: int) -> float:
    """Exponential with full jitter, capped at 5 minutes."""
    return random.uniform(0.5, min(300.0, 2.0**attempts))


async def fail(db: AsyncSession, job: ClaimedJob, error: str) -> str:
    status = "dead" if job.attempts >= MAX_ATTEMPTS else "retrying"
    await db.execute(
        text("""UPDATE jobs SET status = :status, last_error = :error, locked_until = NULL,
                       run_at = now() + make_interval(secs => :delay),
                       finished_at = CASE WHEN :status = 'dead' THEN now() END
                WHERE id = :id AND attempts = :attempts AND status = 'running'"""),
        {
            "status": status,
            "error": error[:2000],
            "delay": backoff_seconds(job.attempts),
            "id": job.id,
            "attempts": job.attempts,
        },
    )
    return status
