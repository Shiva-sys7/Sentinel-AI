import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import joinedload

from app.deps import CurrentUser, Db, Responder
from app.events import publish
from app.models import (
    Alert,
    AlertRollup,
    Analysis,
    Incident,
    Job,
    Service,
    Severity,
    Status,
    TimelineEntry,
    User,
)
from app.queue import enqueue
from app.schemas import (
    AlertOut,
    AlertPage,
    AnalysisOut,
    FeedbackIn,
    IncidentDetail,
    IncidentOut,
    IncidentPage,
    IncidentPatch,
    NoteIn,
    Spread,
    SpreadLane,
    TimelineOut,
)

router = APIRouter(prefix="/v1/incidents", tags=["incidents"])
BUCKETS = 48

TRANSITIONS: dict[Status, set[Status]] = {
    Status.open: {Status.acknowledged, Status.resolved},
    Status.acknowledged: {Status.open, Status.resolved},
    Status.resolved: {Status.open},
}


async def _load(db: Db, user: User, incident_id: uuid.UUID) -> Incident:
    """404, not 403, for another tenant's incident: do not confirm that it exists."""
    incident = (
        await db.execute(
            select(Incident)
            .options(joinedload(Incident.assignee))
            .where(Incident.id == incident_id, Incident.tenant_id == user.tenant_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if incident is None:
        raise HTTPException(404, "Incident not found")
    return incident


@router.get("")
async def list_incidents(
    user: CurrentUser,
    db: Db,
    status: Annotated[list[Status] | None, Query()] = None,
    severity: Annotated[list[Severity] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> IncidentPage:
    """Newest first. Keyset pagination on `number`, which never changes once assigned."""
    where = [Incident.tenant_id == user.tenant_id]
    if status:
        where.append(Incident.status.in_(status))
    if severity:
        where.append(Incident.severity.in_(severity))
    if q and (term := q.replace("\x00", "").strip()):
        match = or_(
            Incident.title.icontains(term, autoescape=True),
            Incident.service.icontains(term, autoescape=True),
        )
        number = term.removeprefix("#")
        if number.isascii() and number.isdigit() and len(number) < 10:
            match = or_(match, Incident.number == int(number))
        where.append(match)
    if cursor:
        where.append(Incident.number < cursor)
    rows = (
        await db.execute(
            select(Incident)
            .options(joinedload(Incident.assignee))
            .where(*where)
            .order_by(Incident.number.desc())
            .limit(limit + 1)
        )
    ).scalars()
    items = [IncidentOut.model_validate(r) for r in rows]
    more = len(items) > limit
    return IncidentPage(items=items[:limit], next_cursor=items[limit - 1].number if more else None)


async def _spread(db: Db, incident: Incident) -> Spread:
    start, end = incident.first_alert_at, incident.last_alert_at
    span = max((end - start).total_seconds(), 1.0)
    rows = await db.execute(select(AlertRollup).where(AlertRollup.incident_id == incident.id))
    services = {
        s.name: s.depends_on
        for s in (
            await db.execute(select(Service).where(Service.tenant_id == incident.tenant_id))
        ).scalars()
    }
    lanes: dict[str, SpreadLane] = {}
    for r in rows.scalars():
        lane = lanes.get(r.service)
        if lane is None:
            lane = lanes[r.service] = SpreadLane(
                service=r.service,
                depends_on=services.get(r.service, []),
                first_at=r.first_at,
                total=0,
                worst=Severity.low,
                buckets=[0] * BUCKETS,
            )
        offset = (r.first_at - start).total_seconds() / span
        lane.buckets[min(BUCKETS - 1, max(0, int(offset * BUCKETS)))] += r.n
        lane.total += r.n
        lane.first_at = min(lane.first_at, r.first_at)
        lane.worst = max(lane.worst, Severity(r.severity), key=lambda s: s.rank)
    for lane in lanes.values():
        lane.depends_on = [d for d in lane.depends_on if d in lanes]
    return Spread(start=start, end=end, lanes=sorted(lanes.values(), key=lambda x: x.first_at))


@router.get("/{incident_id}")
async def get_incident(incident_id: uuid.UUID, user: CurrentUser, db: Db) -> IncidentDetail:
    incident = await _load(db, user, incident_id)
    analysis = (
        await db.execute(
            select(Analysis)
            .where(Analysis.incident_id == incident.id)
            .order_by(Analysis.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    pending = (
        await db.execute(
            select(Job.id)
            .where(
                Job.tenant_id == user.tenant_id,
                Job.dedupe_key == f"analyze:{incident.id}",
                Job.status.in_(("queued", "retrying", "running")),
            )
            .limit(1)
        )
    ).first()
    entries = await db.execute(
        select(TimelineEntry, User.name)
        .outerjoin(User, User.id == TimelineEntry.actor_id)
        .where(TimelineEntry.incident_id == incident.id)
        .order_by(TimelineEntry.id.desc())
        .limit(200)
    )
    return IncidentDetail(
        incident=IncidentOut.model_validate(incident),
        analysis=AnalysisOut.model_validate(analysis) if analysis else None,
        analysis_pending=pending is not None,
        timeline=[
            TimelineOut(
                id=e.id,
                kind=e.kind,
                message=e.message,
                actor_name=name,
                created_at=e.created_at,
            )
            for e, name in entries
        ],
        spread=await _spread(db, incident),
    )


@router.get("/{incident_id}/alerts")
async def list_alerts(
    incident_id: uuid.UUID,
    user: CurrentUser,
    db: Db,
    cursor: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AlertPage:
    """Newest first. The cursor pairs time with id, because many alerts share a timestamp."""
    incident = await _load(db, user, incident_id)
    where = [Alert.incident_id == incident.id]
    if cursor:
        try:
            at_raw, id_raw = cursor.split("_")
            at, last_id = datetime.fromisoformat(at_raw), uuid.UUID(id_raw)
            if at.tzinfo is None:
                raise ValueError("naive timestamp")
        except ValueError as exc:
            raise HTTPException(422, "Invalid cursor") from exc
        where.append(or_(Alert.occurred_at < at, and_(Alert.occurred_at == at, Alert.id < last_id)))
    rows = list(
        (
            await db.execute(
                select(Alert)
                .where(*where)
                .order_by(Alert.occurred_at.desc(), Alert.id.desc())
                .limit(limit + 1)
            )
        ).scalars()
    )
    more, rows = len(rows) > limit, rows[:limit]
    tail = (
        f"{rows[-1].occurred_at.astimezone(UTC):%Y-%m-%dT%H:%M:%S.%fZ}_{rows[-1].id}"
        if more
        else None
    )
    return AlertPage(items=[AlertOut.model_validate(r) for r in rows], next_cursor=tail)


@router.patch("/{incident_id}")
async def update_incident(
    incident_id: uuid.UUID, body: IncidentPatch, user: Responder, db: Db
) -> IncidentOut:
    """Optimistic locking: the UPDATE only matches if nobody changed the incident meanwhile."""
    current = await _load(db, user, incident_id)
    now = datetime.now(UTC)
    values: dict[str, Any] = {}
    notes: list[tuple[str, str]] = []

    if body.status and body.status != current.status:
        if body.status not in TRANSITIONS[Status(current.status)]:
            raise HTTPException(409, f"Cannot go from {current.status} to {body.status}")
        values["status"] = body.status.value
        if body.status is Status.resolved:
            values["resolved_at"] = now
            notes.append(("resolved", "Resolved the incident"))
        elif body.status is Status.acknowledged:
            # The first acknowledgement is what time-to-acknowledge measures.
            values["acknowledged_at"] = current.acknowledged_at or now
            notes.append(("acknowledged", "Acknowledged the incident"))
        else:
            values["resolved_at"] = None
            notes.append(("reopened", "Reopened the incident"))

    if "assignee_id" in body.model_fields_set and body.assignee_id != current.assignee_id:
        message = "Removed the assignee"
        if body.assignee_id:
            assignee = (
                await db.execute(
                    select(User).where(
                        User.id == body.assignee_id, User.tenant_id == user.tenant_id
                    )
                )
            ).scalar_one_or_none()
            if assignee is None:
                raise HTTPException(422, "That person is not in your organisation")
            message = f"Assigned to {assignee.name}"
        values["assignee_id"] = body.assignee_id
        notes.append(("assigned", message))

    where = (Incident.id == current.id, Incident.version == body.version)
    changed = await db.execute(
        update(Incident)
        .where(*where)
        .values(version=Incident.version + (1 if values else 0), **values)
        .returning(Incident.id)
        .execution_options(synchronize_session=False)
    )
    if changed.one_or_none() is None:
        raise HTTPException(409, "Someone else just updated this incident. Review and try again.")
    if values:
        for kind, message in notes:
            db.add(
                TimelineEntry(
                    tenant_id=user.tenant_id,
                    incident_id=current.id,
                    kind=kind,
                    message=message,
                    actor_id=user.id,
                )
            )
        await publish(db, user.tenant_id, "incident", current.id)
    await db.flush()
    return IncidentOut.model_validate(await _load(db, user, incident_id))


@router.post("/{incident_id}/notes", status_code=201)
async def add_note(incident_id: uuid.UUID, body: NoteIn, user: Responder, db: Db) -> TimelineOut:
    incident = await _load(db, user, incident_id)
    entry = TimelineEntry(
        tenant_id=user.tenant_id,
        incident_id=incident.id,
        kind="note",
        message=body.message,
        actor_id=user.id,
    )
    db.add(entry)
    await db.flush()
    await db.refresh(entry)
    await publish(db, user.tenant_id, "incident", incident.id)
    return TimelineOut(
        id=entry.id,
        kind=entry.kind,
        message=entry.message,
        actor_name=user.name,
        created_at=entry.created_at,
    )


@router.post("/{incident_id}/analyze", status_code=202)
async def request_analysis(incident_id: uuid.UUID, user: Responder, db: Db) -> dict[str, bool]:
    incident = await _load(db, user, incident_id)
    queued = await enqueue(
        db,
        tenant_id=user.tenant_id,
        kind="analyze",
        dedupe_key=f"analyze:{incident.id}",
        payload={"incident_id": str(incident.id)},
    )
    return {"queued": queued}


@router.put("/{incident_id}/analyses/{analysis_id}/feedback", status_code=204)
async def rate_analysis(
    incident_id: uuid.UUID, analysis_id: uuid.UUID, body: FeedbackIn, user: Responder, db: Db
) -> None:
    changed = await db.execute(
        update(Analysis)
        .where(
            Analysis.id == analysis_id,
            Analysis.incident_id == incident_id,
            Analysis.tenant_id == user.tenant_id,
        )
        .values(feedback=body.feedback)
        .returning(Analysis.id)
    )
    if changed.one_or_none() is None:
        raise HTTPException(404, "Analysis not found")
