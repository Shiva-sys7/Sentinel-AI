import asyncio
import json
import random
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select, text, update

from app.config import get_settings
from app.db import session_factory
from app.demo.scenarios import FAULTS, fault_alerts
from app.deps import COOKIE, Admin, CurrentUser, Db, Responder, user_for_token
from app.events import broker
from app.ingest import ingest
from app.models import ApiKey, User
from app.schemas import ApiKeyCreated, ApiKeyIn, ApiKeyOut, DayPoint, OverviewOut, UserOut
from app.security import hash_token, new_token

router = APIRouter(prefix="/v1", tags=["organisation"])
HEARTBEAT_SECONDS = 20


@router.get("/users")
async def list_users(user: CurrentUser, db: Db) -> list[UserOut]:
    rows = await db.execute(
        select(User).where(User.tenant_id == user.tenant_id).order_by(User.name)
    )
    return [UserOut.model_validate(r) for r in rows.scalars()]


@router.get("/api-keys")
async def list_keys(user: Admin, db: Db) -> list[ApiKeyOut]:
    rows = await db.execute(
        select(ApiKey).where(ApiKey.tenant_id == user.tenant_id).order_by(ApiKey.created_at.desc())
    )
    return [ApiKeyOut.model_validate(r) for r in rows.scalars()]


@router.post("/api-keys", status_code=201)
async def create_key(body: ApiKeyIn, user: Admin, db: Db) -> ApiKeyCreated:
    """The secret is returned once. Only its hash is stored."""
    secret = new_token("snt_")
    key = ApiKey(
        tenant_id=user.tenant_id, name=body.name, prefix=secret[:10], key_hash=hash_token(secret)
    )
    db.add(key)
    await db.flush()
    await db.refresh(key)
    return ApiKeyCreated(**ApiKeyOut.model_validate(key).model_dump(), secret=secret)


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_key(key_id: uuid.UUID, user: Admin, db: Db) -> None:
    changed = await db.execute(
        update(ApiKey)
        .where(ApiKey.id == key_id, ApiKey.tenant_id == user.tenant_id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
        .returning(ApiKey.id)
    )
    if changed.one_or_none() is None:
        raise HTTPException(404, "API key not found")


_TOTALS = text("""
    SELECT
      (SELECT count(*) FROM alerts WHERE tenant_id = :t AND received_at >= :since
          AND incident_id IS NOT NULL) AS alerts,
      i.*, a.*,
      (SELECT 1000 * percentile_cont(0.95) WITHIN GROUP
          (ORDER BY extract(epoch FROM correlated_at - received_at))
       FROM alerts WHERE tenant_id = :t AND received_at >= :since) AS correlation_p95_ms
    FROM
      (SELECT count(*) AS incidents,
        percentile_cont(0.5) WITHIN GROUP
          (ORDER BY extract(epoch FROM acknowledged_at - opened_at)) AS median_ack_seconds,
        percentile_cont(0.5) WITHIN GROUP
          (ORDER BY extract(epoch FROM resolved_at - opened_at)) AS median_resolve_seconds
       FROM incidents WHERE tenant_id = :t AND opened_at >= :since) i,
      (SELECT count(*) AS analyses,
        count(*) FILTER (WHERE provider = 'claude') AS by_claude,
        count(*) FILTER (WHERE feedback = 'helpful') AS helpful,
        count(*) FILTER (WHERE feedback = 'not_helpful') AS not_helpful,
        coalesce(sum(input_tokens + output_tokens), 0) AS tokens
       FROM analyses WHERE tenant_id = :t AND created_at >= :since) a
""")
_BY_DAY = text("""
    SELECT to_char(d, 'YYYY-MM-DD') AS day,
      (SELECT count(*) FROM alerts WHERE tenant_id = :t
          AND received_at >= d AT TIME ZONE 'UTC'
          AND received_at < (d + interval '1 day') AT TIME ZONE 'UTC') AS alerts,
      (SELECT count(*) FROM incidents WHERE tenant_id = :t
          AND opened_at >= d AT TIME ZONE 'UTC'
          AND opened_at < (d + interval '1 day') AT TIME ZONE 'UTC') AS incidents
    FROM generate_series(CAST(:first AS timestamp), CAST(:last AS timestamp), '1 day') d
    ORDER BY d
""")
_TOP = text("""
    SELECT service, count(*) AS incidents FROM incidents
    WHERE tenant_id = :t AND opened_at >= :since
    GROUP BY service ORDER BY count(*) DESC, service LIMIT 6
""")


@router.get("/overview")
async def overview(
    user: CurrentUser, db: Db, days: Annotated[int, Query(ge=1, le=90)] = 7
) -> OverviewOut:
    """Whole UTC days, ending today, so the totals match the daily bars."""
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    since = today - timedelta(days=days - 1)
    params = {"t": user.tenant_id, "since": since}
    row = (await db.execute(_TOTALS, params)).one()
    by_day = await db.execute(
        _BY_DAY,
        {
            "t": user.tenant_id,
            "first": since.replace(tzinfo=None),
            "last": today.replace(tzinfo=None),
        },
    )
    top = await db.execute(_TOP, params)
    return OverviewOut(
        days=days,
        alerts=row.alerts,
        incidents=row.incidents,
        noise_reduction=max(0.0, 1 - row.incidents / row.alerts) if row.alerts else None,
        median_ack_seconds=row.median_ack_seconds,
        median_resolve_seconds=row.median_resolve_seconds,
        correlation_p95_ms=row.correlation_p95_ms,
        analyses=row.analyses,
        claude_share=row.by_claude / row.analyses if row.analyses else None,
        helpful=row.helpful,
        not_helpful=row.not_helpful,
        tokens=row.tokens,
        by_day=[DayPoint(**r) for r in by_day.mappings()],
        top_services=[dict(r) for r in top.mappings()],
    )


async def _authenticated(token: str | None) -> User | None:
    async with session_factory()() as db:
        return await user_for_token(db, token)


@router.get("/stream", response_class=StreamingResponse)
async def stream(request: Request) -> StreamingResponse:
    """Server-sent events. Takes no request-scoped session: a stream that lives for hours must
    not pin a database connection."""
    token = request.cookies.get(COOKIE)
    user = await _authenticated(token)
    if user is None:
        raise HTTPException(401, "Sign in to continue")
    tenant_id = user.tenant_id

    async def events() -> AsyncIterator[str]:
        with broker.subscribe(tenant_id) as queue:
            yield "retry: 2000\n\n"
            yield f"data: {json.dumps({'type': 'resync'})}\n\n"
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), HEARTBEAT_SECONDS)
                    yield f"data: {json.dumps(message)}\n\n"
                except TimeoutError:
                    # Doubles as the check that ends streams after logout or expiry.
                    if await _authenticated(token) is None:
                        return
                    yield ": keep-alive\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post("/demo/simulate", status_code=202)
async def simulate(user: Responder, db: Db) -> dict[str, int | str]:
    """Sends a realistic outage through the normal ingestion path. Demo mode only."""
    if not get_settings().demo_mode:
        raise HTTPException(404, "Not found")
    rng = random.Random()
    fault = rng.choice(FAULTS)
    run = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    alerts = fault_alerts(rng, fault, now - timedelta(minutes=6), f"sim-{run}", minutes=6)
    accepted = await ingest(db, user.tenant_id, list(alerts))
    return {"alerts": accepted, "scenario": fault.runbook}
