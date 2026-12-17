import asyncio

from sqlalchemy import text

from app import queue
from app.db import session_factory
from app.worker import Worker
from tests.conftest import Org


async def put(org: Org, key: str = "k", delay: float = 0) -> bool:
    async with session_factory()() as db, db.begin():
        return await queue.enqueue(
            db, tenant_id=org.id, kind="correlate", dedupe_key=key, delay=delay
        )


async def take(lease: int = 60) -> queue.ClaimedJob | None:
    async with session_factory()() as db, db.begin():
        await db.execute(text("SET LOCAL lock_timeout = '2s'"))  # fail instead of hanging
        return await queue.claim(db, lease)


async def sql(statement: str) -> list:
    async with session_factory()() as db, db.begin():
        result = await db.execute(text(statement))
        return list(result.all()) if result.returns_rows else []


async def test_queued_jobs_coalesce_but_running_ones_do_not(org: Org) -> None:
    assert await put(org)
    assert not await put(org)
    assert await take()
    assert await put(org)  # the first is running, so new work needs a new job


async def test_delay_is_respected_and_can_be_pulled_forward(org: Org) -> None:
    await put(org, delay=60)
    assert await take() is None
    await put(org, delay=0)
    assert await take() is not None


async def test_claims_skip_jobs_that_another_worker_is_claiming(org: Org) -> None:
    await put(org, "first")
    await put(org, "second")
    async with session_factory()() as a, a.begin():
        held = await queue.claim(a, 60)  # not committed yet
        other = await take()  # must not wait for `a`
        assert held and other and held.id != other.id
        assert await take() is None


async def test_enqueue_blocks_claim_until_commit(org: Org) -> None:
    """The lost-wakeup race. A producer that coalesces into a queued job must keep workers off
    that job until its own data is committed."""
    await put(org)
    async with session_factory()() as producer:
        await producer.begin()
        inserted = await queue.enqueue(producer, tenant_id=org.id, kind="correlate", dedupe_key="k")
        assert not inserted
        assert await take() is None  # skipped, not claimed
        await producer.commit()
    assert await take() is not None


async def test_worker_waits_in_line_for_a_job_that_producers_keep_locked(
    org: Org, worker: Worker
) -> None:
    """Skipping a locked job would leave it until the next poll, up to a second later."""
    ran = asyncio.Event()

    async def handler(_: queue.ClaimedJob) -> None:
        ran.set()

    worker.handlers["correlate"] = handler
    await put(org)
    async with session_factory()() as producer:
        await producer.begin()
        await queue.enqueue(producer, tenant_id=org.id, kind="correlate", dedupe_key="k")
        attempt = asyncio.create_task(worker.run_one())
        await asyncio.sleep(0.2)
        assert not attempt.done()
        await producer.commit()
    assert await asyncio.wait_for(attempt, 2) and ran.is_set()


async def test_expired_lease_is_taken_over_and_old_worker_is_fenced(org: Org) -> None:
    await put(org)
    slow = await take()
    assert slow
    assert await take() is None
    await sql("UPDATE jobs SET locked_until = now() - interval '1 second'")
    fast = await take()
    assert fast and fast.id == slow.id and fast.attempts == 2
    async with session_factory()() as db, db.begin():
        assert not await queue.heartbeat(db, slow, 60)
        assert not await queue.complete(db, slow)
        assert await queue.complete(db, fast)


async def test_failures_back_off_then_go_dead(org: Org, worker: Worker) -> None:
    async def boom(_: queue.ClaimedJob) -> None:
        raise ValueError("boom")

    worker.handlers["correlate"] = boom
    await put(org)
    for _ in range(queue.MAX_ATTEMPTS):
        assert await worker.run_one()
        assert not await worker.run_one()  # backing off
        await sql("UPDATE jobs SET run_at = now()")
    assert not await worker.run_one()
    [(status, attempts, error)] = await sql("SELECT status, attempts, last_error FROM jobs")
    assert (status, attempts, error) == ("dead", 5, "ValueError: boom")


async def test_retrying_job_does_not_block_new_work(org: Org) -> None:
    await put(org)
    job = await take()
    assert job
    await put(org)
    async with session_factory()() as db, db.begin():
        assert await queue.fail(db, job, "x") == "retrying"  # no unique index violation
    assert [r[0] for r in await sql("SELECT status FROM jobs ORDER BY id")] == [
        "retrying",
        "queued",
    ]


async def test_enqueue_rolls_back_with_its_transaction(org: Org) -> None:
    async with session_factory()() as db:
        await db.begin()
        await queue.enqueue(db, tenant_id=org.id, kind="correlate", dedupe_key="k")
        await db.rollback()
    assert await take() is None


async def test_worker_loop_wakes_and_stops(org: Org, worker: Worker) -> None:
    ran = asyncio.Event()

    async def handler(_: queue.ClaimedJob) -> None:
        ran.set()

    worker.handlers["correlate"] = handler
    task = asyncio.create_task(worker.run())
    await asyncio.sleep(0.2)
    await put(org)
    await asyncio.wait_for(ran.wait(), 3)
    worker.stop()
    await asyncio.wait_for(task, 5)
