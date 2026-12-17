"""Creates a demo organisation with a week of history. Safe to run twice."""

import argparse
import asyncio
import random
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.embeddings import make_embedder
from app.ai.retrieval import index_runbook
from app.config import get_settings
from app.db import dispose, session_factory
from app.demo import load_runbooks
from app.demo.scenarios import SERVICES, SimAlert, make_world
from app.ingest import ingest
from app.models import ApiKey, Incident, Role, Runbook, Service, Tenant, TimelineEntry, User
from app.queue import ClaimedJob
from app.security import hash_password, hash_token, new_token
from app.worker import Worker

PASSWORD = "sentinel-demo"  # noqa: S105  (public demo credential)
PEOPLE = [
    ("Asha Raman", "admin@demo.dev", Role.admin),
    ("Mateo Silva", "responder@demo.dev", Role.responder),
    ("Grace Okafor", "viewer@demo.dev", Role.viewer),
]


async def create_tenant(db: AsyncSession, name: str) -> uuid.UUID:
    tenant = Tenant(name=name)
    db.add(tenant)
    await db.flush()
    db.add_all(
        Service(tenant_id=tenant.id, name=n, owner_team=team, depends_on=deps)
        for n, (team, deps) in SERVICES.items()
    )
    embedder = make_embedder(get_settings())
    for title, service, body in load_runbooks():
        runbook = Runbook(tenant_id=tenant.id, title=title, service=service, body=body)
        db.add(runbook)
        await db.flush()
        await index_runbook(db, runbook, embedder)
    return tenant.id


async def history(tenant_id: uuid.UUID, users: list[uuid.UUID], days: int = 7) -> None:
    rng = random.Random(7)
    now = datetime.now(UTC)
    for day in range(days, 0, -1):
        start = now - timedelta(days=day) + timedelta(hours=rng.uniform(0, 12))
        world = make_world(1000 + day, start, faults=rng.randint(2, 4), noise=rng.randint(3, 6))
        async with session_factory()() as db, db.begin():
            await ingest(db, tenant_id, [_prefixed(a, day) for a in world.alerts])
    worker = Worker(get_settings())
    await worker.correlate(ClaimedJob(0, tenant_id, "correlate", {}, 1))

    async with session_factory()() as db, db.begin():
        await db.execute(text("UPDATE jobs SET run_at = now() WHERE status = 'queued'"))
    while await worker.run_one():
        pass

    async with session_factory()() as db, db.begin():
        # History: date it when it happened. correlated_at is cleared so that invented delays
        # never reach the latency figure on the dashboard.
        await db.execute(
            text("""UPDATE alerts SET received_at = occurred_at, correlated_at = NULL
                    WHERE tenant_id = :t"""),
            {"t": tenant_id},
        )
        await db.execute(
            update(Incident)
            .where(Incident.tenant_id == tenant_id)
            .values(opened_at=Incident.first_alert_at)
        )
        incidents = list(
            (await db.execute(select(Incident).where(Incident.tenant_id == tenant_id))).scalars()
        )
        entries = await db.execute(
            select(TimelineEntry).where(TimelineEntry.tenant_id == tenant_id)
        )
        opened = {i.id: i.first_alert_at for i in incidents}
        for e in entries.scalars():
            e.created_at = opened[e.incident_id]
        await db.execute(
            text("""UPDATE analyses a SET created_at = i.first_alert_at FROM incidents i
                    WHERE i.id = a.incident_id AND a.tenant_id = :t"""),
            {"t": tenant_id},
        )
        for i in incidents:
            if i.last_alert_at > now - timedelta(hours=20):
                continue  # leave recent ones open
            person = rng.choice(users)
            i.assignee_id = person
            i.acknowledged_at = i.first_alert_at + timedelta(minutes=rng.uniform(1, 9))
            i.resolved_at = max(
                i.last_alert_at + timedelta(minutes=2),
                i.acknowledged_at + timedelta(minutes=rng.uniform(10, 70)),
            )
            i.status = "resolved"
            for kind, message, at in (
                ("acknowledged", "Acknowledged the incident", i.acknowledged_at),
                ("resolved", "Resolved the incident", i.resolved_at),
            ):
                db.add(
                    TimelineEntry(
                        tenant_id=tenant_id,
                        incident_id=i.id,
                        kind=kind,
                        message=message,
                        actor_id=person,
                        created_at=at,
                    )
                )


def _prefixed(alert: SimAlert, day: int) -> SimAlert:
    return replace(alert, external_id=f"d{day}-{alert.external_id}")


async def main(with_history: bool) -> None:
    async with session_factory()() as db, db.begin():
        if (await db.execute(select(User).where(User.email == PEOPLE[0][1]))).scalar_one_or_none():
            print("Demo data already exists. Nothing to do.")
            return
        tenant_id = await create_tenant(db, "Northwind Commerce")
        users = [
            User(
                tenant_id=tenant_id,
                name=name,
                email=email,
                role=role.value,
                password_hash=hash_password(PASSWORD),
            )
            for name, email, role in PEOPLE
        ]
        db.add_all(users)
        secret = new_token("snt_")
        db.add(
            ApiKey(
                tenant_id=tenant_id,
                name="Demo sender",
                prefix=secret[:10],
                key_hash=hash_token(secret),
            )
        )
    if with_history:
        await history(tenant_id, [u.id for u in users if u.role != "viewer"])
    print(f"Sign in as {PEOPLE[0][1]} with password {PASSWORD}")
    print(f"API key for sending alerts (shown once): {secret}")


async def _run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-history", action="store_true")
    args = parser.parse_args()
    if not get_settings().demo_mode:
        raise SystemExit("Refusing to create demo accounts: set SENTINEL_DEMO_MODE=true first.")
    try:
        await main(not args.no_history)
    finally:
        await dispose()


if __name__ == "__main__":
    asyncio.run(_run())
