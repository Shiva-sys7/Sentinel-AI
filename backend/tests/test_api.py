import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import uvicorn
from sqlalchemy import text

from app.ai.analysis import AnalysisFailed, Evidence, Result
from app.ai.embeddings import LocalEmbedder, Vector
from app.config import get_settings
from app.db import session_factory
from app.ingest import ingest
from app.main import app
from app.queue import ClaimedJob
from app.schemas import AlertIn
from app.worker import Worker
from tests.conftest import PASSWORD, Org, alert, drain, open_incident


async def post_alerts(org: Org, alerts: list[dict]) -> httpx.Response:
    async with org.sender() as s:
        return await s.post("/v1/alerts/batch", json={"alerts": alerts})


# ---- sign-in and permissions ---------------------------------------------------------------


async def test_login_me_logout(org: Org) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        assert (await c.get("/v1/auth/me")).status_code == 401
        bad = {"email": "admin@acme.dev", "password": "nope"}
        assert (await c.post("/v1/auth/login", json=bad)).status_code == 401
        r = await c.post("/v1/auth/login", json={"email": " Admin@ACME.dev ", "password": PASSWORD})
        assert r.status_code == 200
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        assert (await c.get("/v1/auth/me")).json()["user"]["role"] == "admin"
        assert (await c.post("/v1/auth/logout")).status_code == 403  # no CSRF header
        out = await c.post("/v1/auth/logout", headers={"X-Requested-With": "x"})
        assert out.status_code == 204
    # The session is dead on the server, not just forgotten by the browser.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        cookies={"sentinel_session": r.cookies["sentinel_session"]},
    ) as c:
        assert (await c.get("/v1/auth/me")).status_code == 401


async def test_login_is_throttled(org: Org) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        body = {"email": "admin@acme.dev", "password": "wrong"}
        codes = [(await c.post("/v1/auth/login", json=body)).status_code for _ in range(12)]
    assert codes[:10] == [401] * 10
    assert codes[-1] == 429


async def test_roles(org: Org, worker: Worker) -> None:
    incident = await open_incident(org, worker)
    url = f"/v1/incidents/{incident['id']}"
    async with org.client("viewer") as c:
        assert (await c.get(url)).status_code == 200
        patch = {"version": 1, "status": "resolved"}
        assert (await c.patch(url, json=patch)).status_code == 403
        assert (await c.post(f"{url}/notes", json={"message": "x"})).status_code == 403
        assert (await c.post("/v1/demo/simulate")).status_code == 403
    async with org.client("responder") as c:
        assert (await c.get("/v1/api-keys")).status_code == 403


async def test_tenants_are_isolated(org: Org, other_org: Org, worker: Worker) -> None:
    incident = await open_incident(org, worker)
    url = f"/v1/incidents/{incident['id']}"
    async with org.client("admin") as mine:
        runbook = (
            await mine.post("/v1/runbooks", json={"title": "Secret pool plan", "body": "pool"})
        ).json()
        key = (await mine.post("/v1/api-keys", json={"name": "k"})).json()
        analysis = (await mine.get(url)).json()["analysis"]
        assert analysis
    async with other_org.client("admin") as c:
        assert (await c.get("/v1/incidents")).json()["items"] == []
        assert (await c.get("/v1/runbooks")).json() == []
        assert (await c.get("/v1/runbooks/search", params={"q": "secret pool"})).json() == []
        assert len((await c.get("/v1/users")).json()) == 3
        assert (await c.get("/v1/overview")).json()["alerts"] == 0
        rb = {"title": "t", "body": "b"}
        attempts = [
            c.get(url),
            c.get(f"{url}/alerts"),
            c.patch(url, json={"version": 1, "status": "resolved"}),
            c.post(f"{url}/notes", json={"message": "x"}),
            c.post(f"{url}/analyze"),
            c.put(f"{url}/analyses/{analysis['id']}/feedback", json={"feedback": "helpful"}),
            c.put(f"/v1/runbooks/{runbook['id']}", json=rb),
            c.delete(f"/v1/runbooks/{runbook['id']}"),
            c.delete(f"/v1/api-keys/{key['id']}"),
        ]
        assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    async with org.client() as c:
        body = {"version": 1, "assignee_id": str(other_org.users["admin"])}
        assert (await c.patch(url, json=body)).status_code == 422


# ---- ingestion -----------------------------------------------------------------------------


async def test_ingest_is_idempotent(org: Org, worker: Worker) -> None:
    batch = [alert(i) for i in range(5)]
    assert (await post_alerts(org, batch)).json() == {"accepted": 5, "duplicates": 0}
    assert (await post_alerts(org, batch)).json() == {"accepted": 0, "duplicates": 5}
    assert (await post_alerts(org, [alert(9), alert(9)])).json()["accepted"] == 1
    await drain(worker)
    async with org.client() as c:
        [incident] = (await c.get("/v1/incidents")).json()["items"]
    assert incident["alert_count"] == 6


async def test_overlapping_concurrent_batches_do_not_deadlock(org: Org, worker: Worker) -> None:
    ids = list(range(500))  # large enough that the inserts really overlap
    batches = [[alert(i) for i in (ids if n % 2 else reversed(ids))] for n in range(12)]
    responses = await asyncio.gather(*(post_alerts(org, b) for b in batches))
    assert {r.status_code for r in responses} == {202}
    assert sum(r.json()["accepted"] for r in responses) == 500


async def test_batches_lock_rows_in_one_order(org: Org) -> None:
    """Forces the interleaving that deadlocks if a batch is inserted in the order it was sent."""

    def rows(*ids: int) -> list[AlertIn]:
        return [AlertIn.model_validate(alert(i)) for i in ids]

    async def reversed_batch() -> int:
        async with session_factory()() as db, db.begin():
            return await ingest(db, org.id, rows(2, 1))

    async with session_factory()() as db, db.begin():
        await ingest(db, org.id, rows(1))
        blocked = asyncio.create_task(reversed_batch())
        await asyncio.sleep(0.3)  # now waiting for alert 1
        await ingest(db, org.id, rows(2))
    assert await blocked == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"severity": "urgent"},
        {"title": ""},
        {"title": "nul \x00 byte"},
        {"occurred_at": "2026-01-01T00:00:00"},  # no time zone
        {"occurred_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
        {"surprise": 1},
    ],
)
async def test_bad_alerts_are_rejected(org: Org, bad: dict) -> None:
    assert (await post_alerts(org, [alert() | bad])).status_code == 422


async def test_ingest_needs_a_live_key(org: Org) -> None:
    async with org.client("admin") as c:
        key = (await c.post("/v1/api-keys", json={"name": "ci"})).json()
        listed = (await c.get("/v1/api-keys")).json()
        assert "secret" not in listed[0]
        org.api_key = key["secret"]
        assert (await post_alerts(org, [alert()])).status_code == 202
        assert (await c.delete(f"/v1/api-keys/{key['id']}")).status_code == 204
        assert (await post_alerts(org, [alert(1)])).status_code == 401
        # A session cookie is not an API key.
        assert (await c.post("/v1/alerts/batch", json={"alerts": [alert()]})).status_code == 401


async def test_rate_limit_is_exact_under_concurrency(
    org: Org, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "ingest_burst", 50)
    monkeypatch.setattr(get_settings(), "ingest_rate_per_second", 0.001)
    batches = [[alert(n * 10 + i) for i in range(10)] for n in range(12)]
    codes = [r.status_code for r in await asyncio.gather(*(post_alerts(org, b) for b in batches))]
    assert sorted(codes) == [202] * 5 + [429] * 7


# ---- correlation through the worker --------------------------------------------------------


async def test_alerts_become_one_analysed_incident(org: Org, worker: Worker) -> None:
    async with org.client() as c:
        body = "## Mitigation\n1. Kill idle sessions\n2. Shrink the pool"
        await c.post("/v1/runbooks", json={"title": "Connection pool exhausted", "body": body})
    await post_alerts(
        org,
        [alert(i) for i in range(20)]
        + [alert(50, service="api", title="HTTP 5xx rate at 9%", severity="critical")]
        + [alert(51, service="mail", title="Bounce rate at 4%")],
    )
    await drain(worker)
    async with org.client() as c:
        items = (await c.get("/v1/incidents")).json()["items"]
        assert sorted(i["alert_count"] for i in items) == [1, 21]
        assert sorted(i["number"] for i in items) == [1, 2]
        big = next(i for i in items if i["alert_count"] == 21)
        assert big["severity"] == "critical" and set(big["services"]) == {"db", "api"}
        detail = (await c.get(f"/v1/incidents/{big['id']}")).json()
    analysis = detail["analysis"]
    assert analysis["root_service"] == "db"
    assert analysis["steps"][0] == "Kill idle sessions"
    assert analysis["citations"][0]["title"] == "Connection pool exhausted"
    assert not detail["analysis_pending"]
    lanes = {x["service"]: x for x in detail["spread"]["lanes"]}
    assert {s: (sum(x["buckets"]), x["total"], x["worst"]) for s, x in lanes.items()} == {
        "db": (20, 20, "high"),
        "api": (1, 1, "critical"),
    }
    assert {e["kind"] for e in detail["timeline"]} >= {"opened", "spread", "severity", "analysis"}


async def test_no_runbook_is_suggested_when_none_fits(org: Org, worker: Worker) -> None:
    async with org.client() as c:
        body = "## Mitigation\n1. Restart the broker"
        await c.post("/v1/runbooks", json={"title": "Kafka broker down", "body": body})
    incident = await open_incident(org, worker)
    async with org.client() as c:
        analysis = (await c.get(f"/v1/incidents/{incident['id']}")).json()["analysis"]
    assert analysis["steps"] == [] and analysis["citations"] == []
    assert "No runbook matched" in analysis["root_cause"]


async def test_parallel_workers_agree(org: Org) -> None:
    """Many producers and workers at once: no alert lost, none counted twice."""
    workers = [Worker(get_settings()) for _ in range(4)]
    await asyncio.gather(
        *(post_alerts(org, [alert(n * 50 + i) for i in range(50)]) for n in range(10)),
        *(drain(w) for w in workers),
    )
    await asyncio.gather(*(drain(w) for w in workers))
    async with org.client() as c:
        items = (await c.get("/v1/incidents")).json()["items"]
    assert [i["alert_count"] for i in items] == [500]
    async with session_factory()() as db:
        left = await db.execute(text("SELECT count(*) FROM alerts WHERE incident_id IS NULL"))
        assert left.scalar_one() == 0
        rolled_up = await db.execute(text("SELECT sum(n) FROM alert_rollup"))
        assert rolled_up.scalar_one() == 500


async def test_one_tenant_is_correlated_by_one_worker_at_a_time(org: Org) -> None:
    class SlowEmbedder(LocalEmbedder):
        async def embed(self, texts: list[str]) -> Vector:
            await asyncio.sleep(0.3)  # holds both batches open at the same moment
            return self.embed_sync(texts)

    await post_alerts(org, [alert(i) for i in range(10)])
    job = ClaimedJob(0, org.id, "correlate", {}, 1)
    workers = [Worker(get_settings(), embedder=SlowEmbedder()) for _ in range(2)]
    await asyncio.gather(*(w.correlate(job) for w in workers))
    async with org.client() as c:
        items = (await c.get("/v1/incidents")).json()["items"]
    assert [i["alert_count"] for i in items] == [10]


async def test_resolved_incident_is_not_reopened_by_new_alerts(org: Org, worker: Worker) -> None:
    first = await open_incident(org, worker)
    async with org.client() as c:
        await c.patch(f"/v1/incidents/{first['id']}", json={"version": 1, "status": "resolved"})
        await post_alerts(org, [alert(1)])
        await drain(worker)
        items = (await c.get("/v1/incidents")).json()["items"]
    assert [(i["number"], i["status"]) for i in items] == [(2, "open"), (1, "resolved")]


async def test_claude_failure_falls_back_and_says_so(org: Org) -> None:
    class Broken:
        async def analyze(self, evidence: Evidence) -> Result:
            raise AnalysisFailed("overloaded")

    incident = await open_incident(org, Worker(get_settings(), analyzer=Broken()))
    async with org.client() as c:
        analysis = (await c.get(f"/v1/incidents/{incident['id']}")).json()["analysis"]
    assert analysis["provider"] == "local"
    assert "Claude" in analysis["fallback_reason"]


async def test_token_budget_stops_model_calls(org: Org, monkeypatch: pytest.MonkeyPatch) -> None:
    class Spy:
        calls = 0

        async def analyze(self, evidence: Evidence) -> Result:
            self.calls += 1
            raise AssertionError("must not be called")

    spy = Spy()
    monkeypatch.setattr(get_settings(), "llm_daily_token_budget", 0)
    incident = await open_incident(org, Worker(get_settings(), analyzer=spy))
    async with org.client() as c:
        analysis = (await c.get(f"/v1/incidents/{incident['id']}")).json()["analysis"]
    assert spy.calls == 0 and "budget" in analysis["fallback_reason"]


# ---- working an incident -------------------------------------------------------------------


async def test_lifecycle_and_stale_version(org: Org, worker: Worker) -> None:
    incident = await open_incident(org, worker)
    url = f"/v1/incidents/{incident['id']}"
    async with org.client() as c:
        me = str(org.users["responder"])
        r = await c.patch(url, json={"version": 1, "status": "acknowledged", "assignee_id": me})
        assert r.json()["assignee"]["id"] == me and r.json()["version"] == 2
        stale = await c.patch(url, json={"version": 1, "status": "resolved"})
        assert stale.status_code == 409
        resolved = (await c.patch(url, json={"version": 2, "status": "resolved"})).json()
        assert resolved["resolved_at"]
        wrong = await c.patch(url, json={"version": 3, "status": "acknowledged"})
        assert wrong.status_code == 409
        reopened = (await c.patch(url, json={"version": 3, "status": "open"})).json()
        assert reopened["resolved_at"] is None and reopened["acknowledged_at"]
        assert (await c.patch(url, json={"version": 4})).status_code == 422


async def test_simultaneous_edits_have_one_winner(org: Org, worker: Worker) -> None:
    incident = await open_incident(org, worker)
    url = f"/v1/incidents/{incident['id']}"
    async with org.client() as c:
        body = {"version": 1, "status": "acknowledged"}
        codes = [
            r.status_code
            for r in await asyncio.gather(*(c.patch(url, json=body) for _ in range(8)))
        ]
        assert sorted(codes) == [200] + [409] * 7
        timeline = (await c.get(url)).json()["timeline"]
    assert [e["kind"] for e in timeline].count("acknowledged") == 1


async def test_new_alerts_do_not_invalidate_an_open_edit(org: Org, worker: Worker) -> None:
    incident = await open_incident(org, worker)
    await post_alerts(org, [alert(1)])
    await drain(worker)
    async with org.client() as c:
        r = await c.patch(
            f"/v1/incidents/{incident['id']}",
            json={"version": incident["version"], "status": "acknowledged"},
        )
    assert r.status_code == 200 and r.json()["alert_count"] == 2


async def test_notes_and_feedback(org: Org, worker: Worker) -> None:
    incident = await open_incident(org, worker)
    url = f"/v1/incidents/{incident['id']}"
    async with org.client() as c:
        note = await c.post(f"{url}/notes", json={"message": "  looking  "})
        assert note.status_code == 201 and note.json()["message"] == "looking"
        analysis = (await c.get(url)).json()["analysis"]
        path = f"{url}/analyses/{analysis['id']}/feedback"
        assert (await c.put(path, json={"feedback": "helpful"})).status_code == 204
        assert (await c.get(url)).json()["analysis"]["feedback"] == "helpful"
        assert (await c.get("/v1/overview")).json()["helpful"] == 1
        assert (await c.post(f"{url}/analyze")).json() == {"queued": True}
        assert (await c.get(url)).json()["analysis_pending"]


async def test_pagination_and_filters(org: Org, worker: Worker) -> None:
    old = datetime.now(UTC) - timedelta(days=2)
    await post_alerts(
        org,
        [alert(i, occurred_at=(old + timedelta(hours=i)).isoformat()) for i in range(7)]
        + [alert(99, service="mail", severity="low", title="100% of mail bounced")],
    )
    await drain(worker)
    async with org.client() as c:
        seen, cursor = [], None
        while True:
            params = {"limit": 3} | ({"cursor": cursor} if cursor else {})
            page = (await c.get("/v1/incidents", params=params)).json()
            seen += [i["number"] for i in page["items"]]
            cursor = page["next_cursor"]
            if not cursor:
                break
        assert seen == list(range(8, 0, -1))

        async def count(**params: object) -> int:
            r = await c.get("/v1/incidents", params=params)
            assert r.status_code == 200, r.text
            return len(r.json()["items"])

        assert await count(severity="low") == 1
        assert await count(q="MAIL") == 1
        assert await count(q="#3") == 1
        assert await count(q="%") == 8  # a literal percent sign, not a wildcard
        assert await count(q="_") == 0
        assert await count(status=["resolved"]) == 0


async def test_alert_pagination_with_identical_timestamps(org: Org, worker: Worker) -> None:
    at = datetime.now(UTC).isoformat()
    await post_alerts(org, [alert(i, occurred_at=at) for i in range(25)])
    await drain(worker)
    async with org.client() as c:
        [incident] = (await c.get("/v1/incidents")).json()["items"]
        seen, cursor = [], None
        while True:
            params = {"limit": 10} | ({"cursor": cursor} if cursor else {})
            page = (await c.get(f"/v1/incidents/{incident['id']}/alerts", params=params)).json()
            seen += [a["id"] for a in page["items"]]
            cursor = page["next_cursor"]
            if not cursor:
                break
        assert len(seen) == len(set(seen)) == 25
        bad = await c.get(f"/v1/incidents/{incident['id']}/alerts", params={"cursor": "x"})
        assert bad.status_code == 422


# ---- runbooks, overview, live updates ------------------------------------------------------


async def test_runbook_edit_reindexes(org: Org) -> None:
    async with org.client() as c:
        rb = (await c.post("/v1/runbooks", json={"title": "Disk", "body": "expand volume"})).json()
        dup = await c.post("/v1/runbooks", json={"title": "Disk", "body": "x"})
        assert dup.status_code == 409

        async def find(q: str) -> int:
            return len((await c.get("/v1/runbooks/search", params={"q": q})).json())

        assert await find("volume") == 1
        await c.put(f"/v1/runbooks/{rb['id']}", json={"title": "Kafka", "body": "rebalance"})
        assert await find("volume") == 0
        assert await find("rebalance") == 1
        assert await find("!!") == 0
        assert (await c.delete(f"/v1/runbooks/{rb['id']}")).status_code == 204
        assert await find("rebalance") == 0


async def test_overview_counts(org: Org, worker: Worker) -> None:
    async with org.client() as c:
        empty = (await c.get("/v1/overview", params={"days": 7})).json()
        assert empty["noise_reduction"] is None and len(empty["by_day"]) == 7
        await post_alerts(org, [alert(i) for i in range(10)])
        await drain(worker)
        full = (await c.get("/v1/overview")).json()
    assert (full["alerts"], full["incidents"]) == (10, 1)
    assert full["noise_reduction"] == pytest.approx(0.9)
    assert sum(d["alerts"] for d in full["by_day"]) == 10
    assert full["correlation_p95_ms"] > 0


async def test_simulated_outage_uses_the_real_pipeline(org: Org, worker: Worker) -> None:
    async with org.client() as c:
        sent = (await c.post("/v1/demo/simulate")).json()
        await drain(worker)
        items = (await c.get("/v1/incidents")).json()["items"]
    assert sum(i["alert_count"] for i in items) == sent["alerts"] > 0


async def test_live_stream_reaches_only_the_right_tenant(
    org: Org, other_org: Org, worker: Worker
) -> None:
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]

    async def listen(o: Org, got: list, n: int) -> None:
        cookies = {"sentinel_session": o.tokens["viewer"]}
        async with (
            httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", cookies=cookies) as c,
            c.stream("GET", "/v1/stream", timeout=10) as r,
        ):
            assert r.status_code == 200
            async for line in r.aiter_lines():
                if line.startswith("data: "):
                    got.append(json.loads(line[6:]))
                    if len(got) >= n:
                        return

    mine: list = []
    theirs: list = []
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
            assert (await c.get("/v1/stream")).status_code == 401
        a = asyncio.create_task(listen(org, mine, 99))
        b = asyncio.create_task(listen(other_org, theirs, 99))
        await asyncio.sleep(0.8)
        incident = await open_incident(org, worker)
        await asyncio.sleep(0.5)
        for t in (a, b):
            t.cancel()
        await asyncio.gather(a, b, return_exceptions=True)
    finally:
        server.should_exit = True
        await task
    assert {"type": "incident", "incident_id": incident["id"]} in mine
    assert all(m["type"] == "resync" for m in theirs) and theirs


async def test_health_and_metrics(org: Org) -> None:
    async with org.client() as c:
        assert (await c.get("/healthz")).json() == {"status": "ok"}
        assert (await c.get("/readyz")).status_code == 200
        await c.get(f"/v1/incidents/{uuid.uuid4()}")
        body = (await c.get("/metrics")).text
    assert 'route="/v1/incidents/{incident_id}"' in body
