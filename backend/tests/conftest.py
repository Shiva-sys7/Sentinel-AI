import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

os.environ["SENTINEL_DATABASE_URL"] = os.environ.get(
    "SENTINEL_TEST_DATABASE_URL",
    "postgresql+asyncpg://sentinel:sentinel@localhost:5432/sentinel_test",
)
os.environ["SENTINEL_COOKIE_SECURE"] = "false"
os.environ["SENTINEL_DEMO_MODE"] = "true"
os.environ["SENTINEL_ANALYSIS_DEBOUNCE_SECONDS"] = "0"
# Set, not unset: a real key in .env must never be used by the tests.
os.environ["SENTINEL_ANTHROPIC_API_KEY"] = ""
os.environ["SENTINEL_EMBEDDING_PROVIDER"] = "local"

import httpx
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.ai.embeddings import LocalEmbedder
from app.config import get_settings
from app.db import dispose, session_factory
from app.main import app
from app.models import ApiKey, Service, Tenant, User, UserSession
from app.security import hash_password, hash_token, new_token
from app.worker import Worker

PASSWORD = "correct horse battery"
PASSWORD_HASH = hash_password(PASSWORD)
TABLES = (
    "tenants, users, user_sessions, api_keys, services, incidents, alerts, timeline, runbooks, "
    "runbook_chunks, analyses, jobs, rate_buckets"
)


@pytest.fixture(scope="session", autouse=True)
def schema() -> None:
    if "test" not in os.environ["SENTINEL_DATABASE_URL"].rsplit("/", 1)[1]:
        raise RuntimeError("Refusing to wipe a database whose name does not contain 'test'")
    command.upgrade(Config("alembic.ini"), "head")


@pytest_asyncio.fixture(autouse=True)
async def clean(schema: None) -> AsyncIterator[None]:
    async with session_factory()() as db, db.begin():
        await db.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    app.state.embedder = LocalEmbedder()
    yield


@pytest_asyncio.fixture(scope="session", autouse=True)
async def close_pool() -> AsyncIterator[None]:
    yield
    await dispose()


@dataclass
class Org:
    id: uuid.UUID
    users: dict[str, uuid.UUID]
    tokens: dict[str, str]
    api_key: str

    def client(self, role: str = "responder") -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            cookies={"sentinel_session": self.tokens[role]},
            headers={"X-Requested-With": "test"},
        )

    def sender(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {self.api_key}"},
        )


async def make_org(name: str) -> Org:
    key = new_token("snt_")
    users, tokens = {}, {}
    async with session_factory()() as db, db.begin():
        tenant = Tenant(name=name)
        db.add(tenant)
        await db.flush()
        for role in ("viewer", "responder", "admin"):
            user = User(
                tenant_id=tenant.id,
                name=f"{name} {role}",
                email=f"{role}@{name.lower()}.dev",
                role=role,
                password_hash=PASSWORD_HASH,
            )
            db.add(user)
            await db.flush()
            users[role], tokens[role] = user.id, new_token()
            db.add(
                UserSession(
                    token_hash=hash_token(tokens[role]),
                    user_id=user.id,
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
            )
        db.add(ApiKey(tenant_id=tenant.id, name="test", prefix=key[:10], key_hash=hash_token(key)))
        db.add_all(
            [
                Service(tenant_id=tenant.id, name="web", owner_team="t", depends_on=["api"]),
                Service(tenant_id=tenant.id, name="api", owner_team="t", depends_on=["db"]),
                Service(tenant_id=tenant.id, name="db", owner_team="t", depends_on=[]),
                Service(tenant_id=tenant.id, name="mail", owner_team="t", depends_on=[]),
            ]
        )
    return Org(tenant.id, users, tokens, key)


@pytest_asyncio.fixture
async def org() -> Org:
    return await make_org("Acme")


@pytest_asyncio.fixture
async def other_org() -> Org:
    return await make_org("Rival")


@pytest.fixture
def worker() -> Worker:
    return Worker(get_settings())


async def drain(worker: Worker) -> int:
    n = 0
    while await worker.run_one():
        n += 1
    return n


def alert(i: int = 0, **over: object) -> dict[str, object]:
    return {
        "external_id": f"a-{i}",
        "service": "db",
        "severity": "high",
        "title": f"Connection pool at {i}%",
        "occurred_at": (datetime.now(UTC) - timedelta(seconds=60 - i % 60)).isoformat(),
    } | over


async def open_incident(org: Org, worker: Worker) -> dict:
    async with org.sender() as s:
        assert (await s.post("/v1/alerts/batch", json={"alerts": [alert()]})).status_code == 202
    await drain(worker)
    async with org.client() as c:
        return (await c.get("/v1/incidents")).json()["items"][0]
