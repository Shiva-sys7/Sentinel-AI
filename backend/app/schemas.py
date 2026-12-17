import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.models import Role, Severity, Status


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")  # Postgres text cannot store them
    return value


Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120),
    AfterValidator(_no_nul),
]  # fmt: skip
Line = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300),
    AfterValidator(_no_nul),
]  # fmt: skip
LongText = Annotated[str, StringConstraints(max_length=4000), AfterValidator(_no_nul)]
Body = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50_000),
    AfterValidator(_no_nul),
]  # fmt: skip


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginIn(In):
    email: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=254)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class UserOut(Out):
    id: uuid.UUID
    name: str
    email: str
    role: Role


class MeOut(BaseModel):
    user: UserOut
    tenant_name: str
    demo_mode: bool


class AlertIn(In):
    external_id: Name = Field(description="Your id for this alert. Resending it is a no-op.")
    service: Name
    severity: Severity
    title: Line
    description: LongText = ""
    labels: dict[Name, LongText] = Field(default_factory=dict, max_length=30)
    occurred_at: AwareDatetime

    @model_validator(mode="after")
    def _plausible_time(self) -> "AlertIn":
        # A far-future timestamp would keep an incident "recent" forever.
        if self.occurred_at > datetime.now(UTC) + timedelta(minutes=5):
            raise ValueError("occurred_at is in the future")
        return self


class AlertBatchIn(In):
    alerts: list[AlertIn] = Field(min_length=1, max_length=500)


class IngestOut(BaseModel):
    accepted: int
    duplicates: int


class AlertOut(Out):
    id: uuid.UUID
    external_id: str
    service: str
    severity: Severity
    title: str
    description: str
    labels: dict[str, str]
    occurred_at: datetime


class AlertPage(BaseModel):
    items: list[AlertOut]
    next_cursor: str | None


class IncidentOut(Out):
    id: uuid.UUID
    number: int
    title: str
    service: str
    services: list[str]
    severity: Severity
    status: Status
    assignee: UserOut | None = None
    version: int
    alert_count: int
    first_alert_at: datetime
    last_alert_at: datetime
    opened_at: datetime
    acknowledged_at: datetime | None
    resolved_at: datetime | None


class IncidentPage(BaseModel):
    items: list[IncidentOut]
    next_cursor: int | None


class TimelineOut(Out):
    id: int
    kind: str
    message: str
    actor_name: str | None
    created_at: datetime


class CitationOut(BaseModel):
    runbook_id: uuid.UUID
    title: str
    section: str


class AnalysisOut(Out):
    id: uuid.UUID
    provider: Literal["claude", "local"]
    model: str
    fallback_reason: str | None
    summary: str
    root_cause: str
    root_service: str | None
    confidence: float
    steps: list[str]
    citations: list[CitationOut]
    alerts_seen: int
    latency_ms: int
    feedback: Literal["helpful", "not_helpful"] | None
    created_at: datetime


class SpreadLane(BaseModel):
    """Alert counts over time for one service: how the fault travelled."""

    service: str
    depends_on: list[str]
    first_at: datetime
    total: int
    worst: Severity
    buckets: list[int]


class Spread(BaseModel):
    start: datetime
    end: datetime
    lanes: list[SpreadLane]


class IncidentDetail(BaseModel):
    incident: IncidentOut
    analysis: AnalysisOut | None
    analysis_pending: bool
    timeline: list[TimelineOut]
    spread: Spread


class IncidentPatch(In):
    version: int = Field(description="The version you last read. A stale one returns 409.")
    status: Status | None = None
    assignee_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _has_change(self) -> "IncidentPatch":
        if not self.model_fields_set & {"status", "assignee_id"}:
            raise ValueError("send status or assignee_id")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")
        return self


class NoteIn(In):
    message: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=4000),
        AfterValidator(_no_nul),
    ]


class FeedbackIn(In):
    feedback: Literal["helpful", "not_helpful"]


class RunbookIn(In):
    title: Name
    service: Name | None = None
    body: Body


class RunbookOut(Out):
    id: uuid.UUID
    title: str
    service: str | None
    body: str
    updated_at: datetime


class SearchHit(BaseModel):
    runbook_id: uuid.UUID
    title: str
    section: str
    content: str


class ApiKeyIn(In):
    name: Name


class ApiKeyOut(Out):
    id: uuid.UUID
    name: str
    prefix: str
    created_at: datetime
    revoked_at: datetime | None


class ApiKeyCreated(ApiKeyOut):
    secret: str


class DayPoint(BaseModel):
    day: str
    alerts: int
    incidents: int


class OverviewOut(BaseModel):
    days: int
    alerts: int
    incidents: int
    noise_reduction: float | None
    median_ack_seconds: float | None
    median_resolve_seconds: float | None
    correlation_p95_ms: float | None
    analyses: int
    claude_share: float | None
    helpful: int
    not_helpful: int
    tokens: int
    by_day: list[DayPoint]
    top_services: list[dict[str, int | str]]
