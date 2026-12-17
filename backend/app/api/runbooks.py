import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.ai.retrieval import index_runbook, search
from app.deps import CurrentUser, Db, EmbedderDep, Responder
from app.models import Runbook, User
from app.schemas import RunbookIn, RunbookOut, SearchHit

router = APIRouter(prefix="/v1/runbooks", tags=["runbooks"])


async def _load(db: Db, user: User, runbook_id: uuid.UUID, *, lock: bool = False) -> Runbook:
    query = select(Runbook).where(Runbook.id == runbook_id, Runbook.tenant_id == user.tenant_id)
    if lock:
        query = query.with_for_update()
    runbook = (await db.execute(query)).scalar_one_or_none()
    if runbook is None:
        raise HTTPException(404, "Runbook not found")
    return runbook


async def _save(db: Db, runbook: Runbook, embedder: EmbedderDep) -> RunbookOut:
    db.add(runbook)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise HTTPException(409, "A runbook with this title already exists") from exc
    await index_runbook(db, runbook, embedder)
    await db.refresh(runbook)
    return RunbookOut.model_validate(runbook)


@router.get("")
async def list_runbooks(user: CurrentUser, db: Db) -> list[RunbookOut]:
    rows = await db.execute(
        select(Runbook).where(Runbook.tenant_id == user.tenant_id).order_by(Runbook.title)
    )
    return [RunbookOut.model_validate(r) for r in rows.scalars()]


@router.get("/search")
async def search_runbooks(
    user: CurrentUser,
    db: Db,
    embedder: EmbedderDep,
    q: Annotated[str, Query(min_length=2, max_length=500)],
) -> list[SearchHit]:
    hits = await search(db, user.tenant_id, q.replace("\x00", ""), embedder, limit=8)
    return [
        SearchHit(
            runbook_id=h.runbook_id, title=h.runbook_title, section=h.heading, content=h.content
        )
        for h in hits
    ]


@router.post("", status_code=201)
async def create_runbook(
    body: RunbookIn, user: Responder, db: Db, embedder: EmbedderDep
) -> RunbookOut:
    return await _save(db, Runbook(tenant_id=user.tenant_id, **body.model_dump()), embedder)


@router.put("/{runbook_id}")
async def update_runbook(
    runbook_id: uuid.UUID, body: RunbookIn, user: Responder, db: Db, embedder: EmbedderDep
) -> RunbookOut:
    runbook = await _load(db, user, runbook_id, lock=True)
    for field, value in body.model_dump().items():
        setattr(runbook, field, value)
    return await _save(db, runbook, embedder)


@router.delete("/{runbook_id}", status_code=204)
async def delete_runbook(runbook_id: uuid.UUID, user: Responder, db: Db) -> None:
    await db.delete(await _load(db, user, runbook_id))
