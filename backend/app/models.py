"""Schema. Every tenant-owned table carries tenant_id, and every query must filter on it."""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Severity(enum.StrEnum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"

    @property
    def rank(self) -> int:
        return {"low": 0, "medium": 1, "high": 2, "critical": 3}[self.value]


class Status(enum.StrEnum):
    open = "open"
    acknowledged = "acknowledged"
    resolved = "resolved"


class Role(enum.StrEnum):
    viewer = "viewer"
    responder = "responder"
    admin = "admin"

    @property
    def rank(self) -> int:
        return {"viewer": 0, "responder": 1, "admin": 2}[self.value]


class Base(DeclarativeBase):
    type_annotation_map = {  # noqa: RUF012
        str: Text,
        datetime: DateTime(timezone=True),
        uuid.UUID: UUID(as_uuid=True),
        dict[str, Any]: JSONB,
        list[dict[str, Any]]: JSONB,
        list[str]: ARRAY(Text),
        bytes: LargeBinary,
    }


def pk() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def tenant_fk() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))


def now_col() -> Mapped[datetime]:
    return mapped_column(server_default=func.now())


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[uuid.UUID] = pk()
    name: Mapped[str]
    incident_seq: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    created_at: Mapped[datetime] = now_col()


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role in ('viewer','responder','admin')", name="role_valid"),
        CheckConstraint("email = lower(email)", name="email_lower"),
    )
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    email: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    password_hash: Mapped[str]
    role: Mapped[str]
    created_at: Mapped[datetime] = now_col()


class UserSession(Base):
    """Server-side sessions: logout and offboarding take effect immediately, unlike a JWT."""

    __tablename__ = "user_sessions"
    token_hash: Mapped[bytes] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = now_col()


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    name: Mapped[str]
    prefix: Mapped[str]
    key_hash: Mapped[bytes] = mapped_column(unique=True)
    created_at: Mapped[datetime] = now_col()
    revoked_at: Mapped[datetime | None]


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    name: Mapped[str]
    owner_team: Mapped[str]
    depends_on: Mapped[list[str]] = mapped_column(server_default="{}")


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "number"),
        CheckConstraint("status in ('open','acknowledged','resolved')", name="incident_status"),
        CheckConstraint("severity in ('critical','high','medium','low')", name="incident_severity"),
        Index(
            "ix_incidents_active",
            "tenant_id",
            "last_alert_at",
            postgresql_where=text("status <> 'resolved'"),
        ),
        Index("ix_incidents_opened", "tenant_id", "opened_at"),
    )
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    number: Mapped[int]
    title: Mapped[str]
    service: Mapped[str]
    services: Mapped[list[str]]
    severity: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="open", default="open")
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # Bumped only by human edits, so a burst of new alerts never causes a false 409.
    version: Mapped[int] = mapped_column(server_default="1", default=1)
    alert_count: Mapped[int] = mapped_column(server_default="0", default=0)
    fingerprints: Mapped[list[str]] = mapped_column(server_default="{}")
    centroid: Mapped[bytes]
    first_alert_at: Mapped[datetime]
    last_alert_at: Mapped[datetime]
    opened_at: Mapped[datetime] = now_col()
    acknowledged_at: Mapped[datetime | None]
    resolved_at: Mapped[datetime | None]
    # lazy="raise": loading it must be explicit, so an N+1 query is an error, not a surprise.
    assignee: Mapped[User | None] = relationship(lazy="raise")


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        # The sender's id makes ingestion idempotent: retries are no-ops.
        UniqueConstraint("tenant_id", "external_id"),
        CheckConstraint("severity in ('critical','high','medium','low')", name="alert_severity"),
        Index(
            "ix_alerts_uncorrelated",
            "tenant_id",
            "occurred_at",
            postgresql_where=text("incident_id is null"),
        ),
        Index("ix_alerts_incident", "incident_id", "occurred_at"),
        Index("ix_alerts_received", "tenant_id", "received_at"),
    )
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    external_id: Mapped[str]
    service: Mapped[str]
    severity: Mapped[str]
    title: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    labels: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    fingerprint: Mapped[str]
    occurred_at: Mapped[datetime]
    received_at: Mapped[datetime] = now_col()
    correlated_at: Mapped[datetime | None]
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE")
    )


class AlertRollup(Base):
    """Alert counts per 10 seconds. Keeps the incident page fast however many alerts it has."""

    __tablename__ = "alert_rollup"
    incident_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True
    )
    service: Mapped[str] = mapped_column(primary_key=True)
    severity: Mapped[str] = mapped_column(primary_key=True)
    slot: Mapped[datetime] = mapped_column(primary_key=True)
    first_at: Mapped[datetime]
    n: Mapped[int]


class TimelineEntry(Base):
    __tablename__ = "timeline"
    __table_args__ = (Index("ix_timeline_incident", "incident_id", "id"),)
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    kind: Mapped[str]
    message: Mapped[str]
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = now_col()


class Runbook(Base):
    __tablename__ = "runbooks"
    __table_args__ = (UniqueConstraint("tenant_id", "title"),)
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    title: Mapped[str]
    service: Mapped[str | None]
    body: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class RunbookChunk(Base):
    __tablename__ = "runbook_chunks"
    __table_args__ = (
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
        Index("ix_chunks_tenant", "tenant_id"),
        Index("ix_chunks_runbook", "runbook_id"),
    )
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    runbook_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runbooks.id", ondelete="CASCADE"))
    ord: Mapped[int]
    heading: Mapped[str]
    content: Mapped[str]
    embedding: Mapped[bytes]
    # Vectors from different embedders are not comparable, so each row records its own.
    embedder: Mapped[str]
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "setweight(to_tsvector('english'::regconfig, heading), 'A') || "
            "setweight(to_tsvector('english'::regconfig, content), 'B')",
            persisted=True,
        ),
    )


class Analysis(Base):
    __tablename__ = "analyses"
    __table_args__ = (
        Index("ix_analyses_incident", "incident_id", "created_at"),
        Index("ix_analyses_tenant", "tenant_id", "created_at"),
        CheckConstraint("feedback in ('helpful','not_helpful')", name="feedback_valid"),
    )
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    provider: Mapped[str]
    model: Mapped[str]
    fallback_reason: Mapped[str | None]
    summary: Mapped[str]
    root_cause: Mapped[str]
    root_service: Mapped[str | None]
    confidence: Mapped[float] = mapped_column(Float)
    steps: Mapped[list[str]]
    citations: Mapped[list[dict[str, Any]]]
    alerts_seen: Mapped[int]
    input_tokens: Mapped[int] = mapped_column(server_default="0", default=0)
    output_tokens: Mapped[int] = mapped_column(server_default="0", default=0)
    latency_ms: Mapped[int]
    feedback: Mapped[str | None]
    created_at: Mapped[datetime] = now_col()


class Job(Base):
    """Queue table. See app/queue.py for the claiming protocol."""

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "status in ('queued','retrying','running','done','dead')", name="job_status"
        ),
        # At most one *queued* job per key. Running and retrying jobs do not count, so work
        # that arrives while a job runs always gets a fresh job.
        Index(
            "uq_jobs_dedupe",
            "dedupe_key",
            unique=True,
            postgresql_where=text("status = 'queued'"),
        ),
        Index(
            "ix_jobs_ready",
            "run_at",
            postgresql_where=text("status in ('queued','retrying')"),
        ),
        Index("ix_jobs_running", "locked_until", postgresql_where=text("status = 'running'")),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    kind: Mapped[str]
    dedupe_key: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    status: Mapped[str] = mapped_column(server_default="queued", default="queued")
    attempts: Mapped[int] = mapped_column(server_default="0", default=0)
    run_at: Mapped[datetime] = now_col()
    locked_until: Mapped[datetime | None]
    last_error: Mapped[str | None]
    created_at: Mapped[datetime] = now_col()
    finished_at: Mapped[datetime | None]


class RateBucket(Base):
    __tablename__ = "rate_buckets"
    key: Mapped[str] = mapped_column(primary_key=True)
    tokens: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
