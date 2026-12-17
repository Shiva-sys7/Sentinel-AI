"""Measures the real system: API process, worker process and Postgres, over HTTP.

    SENTINEL_LOAD_DATABASE_URL=postgresql+asyncpg://.../sentinel_load python loadtest/run.py

Wipes that database. Writes docs/metrics/performance.json.
"""

import asyncio
import json
import os
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
URL = os.environ.get(
    "SENTINEL_LOAD_DATABASE_URL",
    "postgresql+asyncpg://sentinel:sentinel@localhost:5432/sentinel_load",
)
if "load" not in URL.rsplit("/", 1)[1]:
    raise SystemExit("Refusing to wipe a database whose name does not contain 'load'")
ENV = os.environ | {
    "SENTINEL_DATABASE_URL": URL,
    "SENTINEL_INGEST_RATE_PER_SECOND": "1000000",
    "SENTINEL_INGEST_BURST": "1000000",
    "SENTINEL_ANTHROPIC_API_KEY": "",  # never spend money on a load test
    "SENTINEL_EMBEDDING_PROVIDER": "local",
}
os.environ.update(ENV)
sys.path.insert(0, str(BACKEND))

from sqlalchemy import text  # noqa: E402

from app.db import dispose, session_factory  # noqa: E402
from app.models import ApiKey, User, UserSession  # noqa: E402
from app.security import hash_token, new_token  # noqa: E402
from app.seed import create_tenant  # noqa: E402

API = "http://127.0.0.1:8010"


def load(mode: str, path: str, secret: str, seconds: int, conns: int, batch: int = 0, rate: int = 0):
    args = [mode, API + path, secret, seconds, conns, batch, rate]
    out = subprocess.run(
        ["node", "load.mjs", *map(str, args)],
        cwd=ROOT / "loadtest", capture_output=True, text=True, check=True,
    )  # fmt: skip
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["failed"] == 0, f"{path}: {result['failed']} requests failed"
    return result


async def one(sql: str, **params):
    async with session_factory()() as db:
        return (await db.execute(text(sql), params)).one()


async def drained() -> float:
    """Waits for the worker to finish. Returns how long that took."""
    started = time.perf_counter()
    while (await one("SELECT count(*) FROM alerts WHERE incident_id IS NULL"))[0]:
        await asyncio.sleep(0.05)
    return time.perf_counter() - started


LATENCY = """
    SELECT count(*) AS n,
      percentile_cont(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP
        (ORDER BY 1000 * extract(epoch FROM correlated_at - received_at)) AS p
    FROM alerts WHERE received_at >= :since
"""


async def main() -> None:
    subprocess.run(["alembic", "upgrade", "head"], cwd=BACKEND, env=ENV, check=True, capture_output=True)
    key, session = new_token("snt_"), new_token()
    async with session_factory()() as db, db.begin():
        await db.execute(text("TRUNCATE tenants, jobs, rate_buckets CASCADE"))
        tenant = await create_tenant(db, "Load")
        user = User(tenant_id=tenant, name="L", email="l@load.dev", role="admin", password_hash="x")
        db.add(user)
        await db.flush()
        db.add(ApiKey(tenant_id=tenant, name="l", prefix=key[:10], key_hash=hash_token(key)))
        expires = datetime.now(UTC) + timedelta(hours=1)
        db.add(UserSession(token_hash=hash_token(session), user_id=user.id, expires_at=expires))

    procs = [
        subprocess.Popen(
            [sys.executable, "-m", *cmd], cwd=BACKEND, env=ENV,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for cmd in (
            ["uvicorn", "app.main:app", "--port", "8010", "--no-access-log"],
            ["app.worker"],
        )
    ]  # fmt: skip
    report = {
        "environment": {
            "cpus": os.cpu_count(),
            "python": platform.python_version(),
            "postgres": (await one("SHOW server_version"))[0],
            "note": "One API process, one worker process, Postgres and the load generator all "
            "share this machine. Postgres runs with default settings, including fsync.",
        }
    }
    try:
        await asyncio.sleep(3)
        load("ingest", "/v1/alerts/batch", key, 3, 4, 100)  # warm-up, not reported
        await drained()

        # 1. A steady, realistic stream: how long until an alert is in an incident?
        since = datetime.now(UTC)
        steady = load("ingest", "/v1/alerts/batch", key, 30, 5, 10, 50)
        await drained()
        row = await one(LATENCY, since=since)
        report["steady_500_alerts_per_second"] = {
            "alerts": row.n,
            "http": steady,
            "alert_to_incident_ms": dict(zip(("p50", "p95", "p99"), map(round, row.p), strict=True)),
        }

        # 2. A flood: as fast as it will go.
        since = datetime.now(UTC)
        flood = load("ingest", "/v1/alerts/batch", key, 30, 8, 100)
        behind = await drained()
        row = await one(LATENCY, since=since)
        report["flood_batches_of_100"] = {
            "alerts": row.n,
            "alerts_per_second": round(row.n / 30),
            "http": flood,
            "seconds_to_clear_backlog": round(behind, 2),
            "alert_to_incident_ms": dict(zip(("p50", "p95", "p99"), map(round, row.p), strict=True)),
        }

        # 3. Reads, with all of that in the database.
        async with session_factory()() as db:
            await (await db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})).execute(
                text("VACUUM ANALYZE alerts")
            )
        total = (await one("SELECT count(*) FROM alerts"))[0]
        incident = await one("SELECT id, alert_count FROM incidents ORDER BY alert_count DESC LIMIT 1")
        report["reads"] = {
            "alerts_in_database": total,
            "alerts_in_the_opened_incident": incident.alert_count,
            "incident_list": load("read", "/v1/incidents", session, 15, 10),
            "incident_alerts_page": load("read", f"/v1/incidents/{incident.id}/alerts", session, 15, 10),
            "incident_detail": load("read", f"/v1/incidents/{incident.id}", session, 15, 10),
        }
        left = await one("SELECT count(*) FROM jobs WHERE status = 'dead'")
        counted = await one("SELECT sum(alert_count) FROM incidents")
        assert counted[0] == total and left[0] == 0, "alerts were lost or jobs died"
        report["integrity"] = {"alerts_sent": total, "alerts_in_incidents": counted[0], "dead_jobs": 0}
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(90)
        await dispose()

    out = ROOT / "docs" / "metrics" / "performance.json"
    out.write_text(json.dumps(report, indent=2, default=int) + "\n")
    print(out.read_text())


if __name__ == "__main__":
    asyncio.run(main())
