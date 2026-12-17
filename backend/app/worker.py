"""Background worker: correlates alerts into incidents and writes analyses."""

import asyncio
import contextlib
import signal
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import structlog
from prometheus_client import start_http_server
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import queue
from app.ai.analysis import (
    AlertGroup,
    AnalysisFailed,
    Analyzer,
    Evidence,
    LocalAnalyzer,
    Result,
    make_analyzer,
    rank_root_services,
    search_query,
)
from app.ai.correlation import Candidate, Correlator, Incoming, ServiceGraph, Weights
from app.ai.embeddings import Embedder, from_bytes, make_embedder, to_bytes
from app.ai.retrieval import find_runbooks
from app.config import Settings, get_settings
from app.db import dispose, raw_dsn, session_factory
from app.events import publish
from app.models import Alert, Analysis, Incident, Service, Severity, Status, Tenant, TimelineEntry
from app.observability import (
    ANALYSES,
    CORRELATION_SECONDS,
    JOB_SECONDS,
    JOBS,
    LLM_TOKENS,
    QUEUE_DEPTH,
    configure_logging,
)

log = structlog.get_logger()
BATCH = 500
# Re-analyse as evidence grows, but only a handful of times however large the flood.
MILESTONES = (1, 10, 50, 250, 1000)


# Runs in the transaction that assigns the alerts, so the counts can never drift from them.
_ROLL_UP = text("""
    INSERT INTO alert_rollup AS r (incident_id, service, severity, slot, first_at, n)
    SELECT incident_id, service, severity,
           date_bin('10 seconds', occurred_at, 'epoch'), min(occurred_at), count(*)
    FROM alerts WHERE id = ANY(CAST(:ids AS uuid[]))
    GROUP BY 1, 2, 3, 4
    ON CONFLICT (incident_id, service, severity, slot) DO UPDATE
    SET n = r.n + excluded.n, first_at = LEAST(r.first_at, excluded.first_at)
""")


def crossed_milestone(before: int, after: int) -> bool:
    return any(before < m <= after for m in MILESTONES)


async def load_graph(db: AsyncSession, tenant_id: uuid.UUID) -> dict[str, list[str]]:
    rows = await db.execute(
        select(Service.name, Service.depends_on).where(Service.tenant_id == tenant_id)
    )
    return {name: deps for name, deps in rows}


class Worker:
    def __init__(
        self,
        settings: Settings,
        embedder: Embedder | None = None,
        analyzer: Analyzer | None = None,
    ) -> None:
        self.settings = settings
        self.embedder = embedder or make_embedder(settings)
        self.analyzer = analyzer or make_analyzer(settings)
        self.fallback = LocalAnalyzer()
        self.weights = Weights(
            threshold=settings.correlation_threshold,
            window=timedelta(minutes=settings.correlation_window_minutes),
            repeat_window=timedelta(minutes=settings.correlation_repeat_minutes),
        )
        self.handlers: dict[str, Callable[[queue.ClaimedJob], Awaitable[None]]] = {
            "correlate": self.correlate,
            "analyze": self.analyze,
        }
        self._wake = asyncio.Event()
        self._stopping = asyncio.Event()

    # ---- correlation -------------------------------------------------------------------

    async def correlate(self, job: queue.ClaimedJob) -> None:
        while await self._correlate_batch(job.tenant_id) == BATCH:
            pass

    async def _correlate_batch(self, tenant_id: uuid.UUID) -> int:
        async with session_factory()() as db, db.begin():
            # One correlator per tenant: two at once would each open their own incident for
            # the same outage. Different tenants still run in parallel.
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                {"k": f"correlate:{tenant_id}"},
            )
            alerts = list(
                (
                    await db.execute(
                        select(Alert)
                        .where(Alert.tenant_id == tenant_id, Alert.incident_id.is_(None))
                        .order_by(Alert.occurred_at, Alert.id)
                        .limit(BATCH)
                    )
                ).scalars()
            )
            if not alerts:
                return 0
            window = max(self.weights.window, self.weights.repeat_window)
            # Row locks stop someone resolving an incident while alerts are being added to it.
            incidents = {
                i.id: i
                for i in (
                    await db.execute(
                        select(Incident)
                        .where(
                            Incident.tenant_id == tenant_id,
                            Incident.status != Status.resolved,
                            Incident.last_alert_at >= alerts[0].occurred_at - window,
                            Incident.first_alert_at <= alerts[-1].occurred_at + window,
                        )
                        .order_by(Incident.id)
                        .with_for_update(key_share=True)
                    )
                ).scalars()
            }
            before = {i.id: i.alert_count for i in incidents.values()}
            graph = ServiceGraph(await load_graph(db, tenant_id))
            correlator = Correlator(
                graph,
                self.weights,
                [
                    Candidate(
                        i.id,
                        from_bytes(i.centroid),
                        i.alert_count,
                        set(i.services),
                        set(i.fingerprints),
                        i.first_alert_at,
                        i.last_alert_at,
                    )
                    for i in incidents.values()
                ],
            )
            vectors = await self.embedder.embed([f"{a.title} {a.description}" for a in alerts])
            assigned: list[uuid.UUID] = []
            touched: set[uuid.UUID] = set()
            entries: list[TimelineEntry] = []

            for alert, vector in zip(alerts, vectors, strict=True):
                decision = correlator.assign(
                    Incoming(
                        service=alert.service,
                        fingerprint=alert.fingerprint,
                        vector=vector,
                        occurred_at=alert.occurred_at,
                        low_severity=alert.severity == Severity.low,
                        mentions=graph.mentioned(f"{alert.title} {alert.description}"),
                    )
                )
                assigned.append(decision.incident_id)
                touched.add(decision.incident_id)
                incident = incidents.get(decision.incident_id)

                def note(kind: str, message: str, at: uuid.UUID = decision.incident_id) -> None:
                    entries.append(
                        TimelineEntry(
                            tenant_id=tenant_id, incident_id=at, kind=kind, message=message
                        )
                    )

                if incident is None:
                    incident = incidents[decision.incident_id] = Incident(
                        id=decision.incident_id,
                        tenant_id=tenant_id,
                        title=alert.title,
                        service=alert.service,
                        services=[alert.service],
                        severity=alert.severity,
                    )
                    note("opened", f"Opened from an alert on {alert.service}")
                else:
                    if alert.service not in incident.services:
                        incident.services = [*incident.services, alert.service]
                        note(
                            "spread",
                            f"Spread to {alert.service} (match score {decision.score:.2f})",
                        )
                    if Severity(alert.severity).rank > Severity(incident.severity).rank:
                        note(
                            "severity",
                            f"Severity raised from {incident.severity} to {alert.severity}",
                        )
                        incident.severity = alert.severity
                        incident.title, incident.service = alert.title, alert.service

            fresh = [incidents[i] for i in dict.fromkeys(assigned) if i not in before]
            if fresh:
                last = (
                    await db.execute(
                        update(Tenant)
                        .where(Tenant.id == tenant_id)
                        .values(incident_seq=Tenant.incident_seq + len(fresh))
                        .returning(Tenant.incident_seq)
                        .execution_options(synchronize_session=False)
                    )
                ).scalar_one()
                for n, incident in enumerate(fresh, start=last - len(fresh) + 1):
                    incident.number = n
            for c in correlator.candidates:
                if c.id in touched:
                    incident = incidents[c.id]
                    incident.centroid = to_bytes(c.centroid)
                    incident.alert_count = c.count
                    incident.fingerprints = sorted(c.fingerprints)
                    incident.first_alert_at = c.first_at
                    incident.last_alert_at = c.last_at
            db.add_all(fresh)
            await db.flush()
            db.add_all(entries)
            await db.flush()
            latencies = await db.execute(
                text("""
                    UPDATE alerts a
                    SET incident_id = t.incident_id, correlated_at = clock_timestamp()
                    FROM unnest(CAST(:ids AS uuid[]), CAST(:incidents AS uuid[]))
                         AS t(id, incident_id)
                    WHERE a.id = t.id
                    RETURNING extract(epoch FROM a.correlated_at - a.received_at)
                """),
                {"ids": [a.id for a in alerts], "incidents": assigned},
            )
            await db.execute(_ROLL_UP, {"ids": [a.id for a in alerts]})
            for seconds in latencies.scalars():
                CORRELATION_SECONDS.observe(float(seconds))

            for incident_id in sorted(touched):
                await publish(db, tenant_id, "incident", incident_id)
                if crossed_milestone(
                    before.get(incident_id, 0), incidents[incident_id].alert_count
                ):
                    await queue.enqueue(
                        db,
                        tenant_id=tenant_id,
                        kind="analyze",
                        dedupe_key=f"analyze:{incident_id}",
                        payload={"incident_id": str(incident_id)},
                        delay=self.settings.analysis_debounce_seconds,
                    )
            return len(alerts)

    # ---- analysis ----------------------------------------------------------------------

    async def _gather(
        self, tenant_id: uuid.UUID, incident_id: uuid.UUID
    ) -> tuple[Evidence, int] | None:
        async with session_factory()() as db:
            rows = (
                await db.execute(
                    select(
                        Alert.service,
                        func.min(Alert.title),
                        func.min(Alert.description),
                        func.array_agg(Alert.severity.distinct()),
                        func.count(),
                        func.min(Alert.occurred_at).label("first_at"),
                    )
                    .where(Alert.incident_id == incident_id, Alert.tenant_id == tenant_id)
                    .group_by(Alert.service, Alert.fingerprint)
                    .order_by("first_at")
                )
            ).all()
            if not rows:
                return None
            groups = [
                AlertGroup(s, t, d, max((Severity(x) for x in sev), key=lambda x: x.rank), n, at)
                for s, t, d, sev, n, at in rows
            ]
            graph = await load_graph(db, tenant_id)
            likely = rank_root_services(Evidence(groups, graph, []))[0]
            chunks = await find_runbooks(db, tenant_id, search_query(groups, likely), self.embedder)
            spent = (
                await db.execute(
                    select(
                        func.coalesce(func.sum(Analysis.input_tokens + Analysis.output_tokens), 0)
                    ).where(
                        Analysis.tenant_id == tenant_id,
                        Analysis.created_at > datetime.now(UTC) - timedelta(days=1),
                    )
                )
            ).scalar_one()
            return Evidence(groups, graph, chunks), int(spent)

    async def analyze(self, job: queue.ClaimedJob) -> None:
        incident_id = uuid.UUID(job.payload["incident_id"])
        gathered = await self._gather(job.tenant_id, incident_id)
        if gathered is None:
            return
        evidence, spent = gathered

        # No transaction is open here: a 45-second model call must not hold a connection.
        result = await self._run_analyzer(evidence, spent)

        draft = result.draft
        async with session_factory()() as db, db.begin():
            db.add(
                Analysis(
                    tenant_id=job.tenant_id,
                    incident_id=incident_id,
                    provider=result.provider,
                    model=result.model,
                    fallback_reason=result.fallback_reason,
                    summary=draft.summary,
                    root_cause=draft.root_cause,
                    root_service=draft.root_service,
                    confidence=draft.confidence,
                    steps=draft.steps,
                    citations=[
                        {
                            "runbook_id": str(c.runbook_id),
                            "title": c.runbook_title,
                            "section": c.heading,
                        }
                        for c in result.cited
                    ],
                    alerts_seen=sum(g.count for g in evidence.groups),
                    input_tokens=result.input_tokens,
                    output_tokens=result.output_tokens,
                    latency_ms=result.latency_ms,
                )
            )
            db.add(
                TimelineEntry(
                    tenant_id=job.tenant_id,
                    incident_id=incident_id,
                    kind="analysis",
                    message=f"Analysis points to {draft.root_service}",
                )
            )
            await publish(db, job.tenant_id, "incident", incident_id)
        ANALYSES.labels(result.provider, str(result.fallback_reason is not None).lower()).inc()
        LLM_TOKENS.labels("input").inc(result.input_tokens)
        LLM_TOKENS.labels("output").inc(result.output_tokens)

    async def _run_analyzer(self, evidence: Evidence, spent: int) -> Result:
        if isinstance(self.analyzer, LocalAnalyzer):
            return await self.analyzer.analyze(evidence)
        if spent >= self.settings.llm_daily_token_budget:
            reason = "Daily token budget reached"
        else:
            try:
                return await self.analyzer.analyze(evidence)
            except AnalysisFailed as exc:
                log.warning("analysis_fallback", error=str(exc))
                reason = "Claude was unavailable or gave an unusable answer"
        result = await self.fallback.analyze(evidence)
        result.fallback_reason = reason
        return result

    # ---- job loop ----------------------------------------------------------------------

    async def run_one(self) -> bool:
        """Claims and runs one job. Returns False when nothing is ready."""
        lease = self.settings.job_lease_seconds
        async with session_factory()() as db, db.begin():
            job = await queue.claim(db, lease) or await queue.claim_contended(db, lease)
        if job is None:
            return False
        started = time.perf_counter()
        try:
            if job.attempts > queue.MAX_ATTEMPTS:
                # Only reachable when the job keeps killing its worker before fail() can run.
                raise RuntimeError("worker died on every attempt")
            await self._run_with_lease(job, lease)
        except Exception as exc:
            log.exception("job_failed", job_id=job.id, kind=job.kind, attempt=job.attempts)
            async with session_factory()() as db, db.begin():
                outcome = await queue.fail(db, job, f"{type(exc).__name__}: {exc}")
        else:
            async with session_factory()() as db, db.begin():
                outcome = "done" if await queue.complete(db, job) else "lost_lease"
        JOBS.labels(job.kind, outcome).inc()
        JOB_SECONDS.labels(job.kind).observe(time.perf_counter() - started)
        return True

    async def _run_with_lease(self, job: queue.ClaimedJob, lease: int) -> None:
        async def beat() -> None:
            while True:
                await asyncio.sleep(lease / 3)
                async with session_factory()() as db, db.begin():
                    if not await queue.heartbeat(db, job, lease):
                        raise RuntimeError("lease lost")

        work = asyncio.ensure_future(self.handlers[job.kind](job))
        heart = asyncio.create_task(beat())
        try:
            await asyncio.wait({work, heart}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                await heart  # raises: the lease is gone, so stop working on this job
            await work
        finally:
            for task in (work, heart):
                task.cancel()
            await asyncio.gather(work, heart, return_exceptions=True)

    async def _slot(self) -> None:
        while not self._stopping.is_set():
            self._wake.clear()  # before claiming, so a wake-up during the claim is not lost
            try:
                if await self.run_one():
                    continue
            except Exception:
                log.exception("worker_slot_error")  # e.g. the database is restarting
                await asyncio.sleep(1)
            if self._stopping.is_set():
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), 1.0)

    async def _listen(self) -> None:
        """Wakes idle slots at once. Polling covers for it whenever it is disconnected."""
        while True:
            with contextlib.suppress(OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
                conn: asyncpg.Connection[Any] = await asyncpg.connect(raw_dsn())
                try:
                    await conn.add_listener(queue.CHANNEL, lambda *_: self._wake.set())
                    while not conn.is_closed():
                        await asyncio.sleep(5)
                        await conn.execute("SELECT 1")
                finally:
                    conn.terminate()
            await asyncio.sleep(1)

    async def _housekeeping(self) -> None:
        while True:
            try:
                async with session_factory()() as db, db.begin():
                    await db.execute(
                        text("DELETE FROM jobs WHERE status = 'done' "
                             "AND finished_at < now() - interval '1 day'")
                    )  # fmt: skip
                    await db.execute(text("DELETE FROM user_sessions WHERE expires_at < now()"))
                    await db.execute(
                        text("DELETE FROM rate_buckets WHERE updated_at < now() - interval '1 day'")
                    )
                    counts = {
                        status: n
                        for status, n in await db.execute(
                            text("SELECT status, count(*) FROM jobs GROUP BY 1")
                        )
                    }
                for status in ("queued", "retrying", "running", "dead"):
                    QUEUE_DEPTH.labels(status).set(counts.get(status, 0))
            except Exception:
                log.exception("housekeeping_error")
            await asyncio.sleep(15)

    async def run(self) -> None:
        background = [
            asyncio.create_task(self._listen()),
            asyncio.create_task(self._housekeeping()),
        ]
        slots = [asyncio.create_task(self._slot()) for _ in range(self.settings.worker_concurrency)]
        log.info("worker_started", slots=len(slots), analyzer=type(self.analyzer).__name__)
        await self._stopping.wait()
        log.info("worker_draining")
        await asyncio.wait(slots, timeout=self.settings.job_lease_seconds)
        for task in (*slots, *background):
            task.cancel()
        await asyncio.gather(*slots, *background, return_exceptions=True)

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()


async def main() -> None:
    configure_logging()
    worker = Worker(get_settings())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, worker.stop)
    start_http_server(9100)
    try:
        await worker.run()
    finally:
        await dispose()


if __name__ == "__main__":
    asyncio.run(main())
