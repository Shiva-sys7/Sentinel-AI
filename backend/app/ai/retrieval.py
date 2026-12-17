"""Hybrid runbook search: Postgres full-text ranking + exact vector search, fused by rank."""

import re
import uuid
from dataclasses import dataclass
from typing import Literal

import numpy as np
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.embeddings import Embedder, from_bytes, to_bytes
from app.models import Runbook, RunbookChunk

Mode = Literal["hybrid", "text", "vector"]
RRF_K = 60
POOL = 20


@dataclass(frozen=True, slots=True)
class Chunk:
    id: uuid.UUID
    runbook_id: uuid.UUID
    runbook_title: str
    heading: str
    content: str
    score: float  # fused rank score: orders results, says nothing about absolute relevance
    similarity: float = 0.0  # cosine to the query: is this chunk relevant at all?


def split_markdown(body: str, max_chars: int = 1200) -> list[tuple[str, str]]:
    """One chunk per '## ' section; long sections split on blank lines."""
    chunks: list[tuple[str, str]] = []
    for section in re.split(r"(?m)^(?=## )", body):
        if not section.strip():
            continue
        heading, content = "Overview", section.strip()
        if section.startswith("## "):
            first, _, rest = section.partition("\n")
            heading, content = first[3:].strip(), rest.strip()
        part = ""
        for paragraph in re.split(r"\n\s*\n", content):
            if part and len(part) + len(paragraph) > max_chars:
                chunks.append((heading, part))
                part = ""
            part = f"{part}\n\n{paragraph}".strip()
        if part:
            chunks.append((heading, part))
    return chunks


async def index_runbook(db: AsyncSession, runbook: Runbook, embedder: Embedder) -> int:
    """Rebuilds a runbook's chunks in the caller's transaction, so search never sees a mix."""
    sections = split_markdown(runbook.body)
    vectors = await embedder.embed([f"{runbook.title}\n{h}\n{c}" for h, c in sections])
    await db.execute(delete(RunbookChunk).where(RunbookChunk.runbook_id == runbook.id))
    db.add_all(
        RunbookChunk(
            tenant_id=runbook.tenant_id,
            runbook_id=runbook.id,
            ord=i,
            # The title goes in the heading so full-text search can match it.
            heading=f"{runbook.title}: {heading}",
            content=content,
            embedding=to_bytes(vector),
            embedder=embedder.name,
        )
        for i, ((heading, content), vector) in enumerate(zip(sections, vectors, strict=True))
    )
    await db.flush()
    return len(sections)


# plainto_tsquery ANDs its terms, which returns nothing for a long alert. Turning & into |
# matches any term and leaves ts_rank_cd to order the results.
_TEXT_SEARCH = text("""
    WITH q AS (
        SELECT replace(plainto_tsquery('english', :query)::text, '&', '|')::tsquery AS query
    )
    SELECT c.id FROM runbook_chunks c, q
    WHERE c.tenant_id = :tenant_id AND c.tsv @@ q.query
    ORDER BY ts_rank_cd(c.tsv, q.query, 1) DESC, c.id
    LIMIT :pool
""")


async def _text_ranking(db: AsyncSession, tenant_id: uuid.UUID, query: str) -> list[uuid.UUID]:
    rows = await db.execute(_TEXT_SEARCH, {"tenant_id": tenant_id, "query": query, "pool": POOL})
    return list(rows.scalars())


async def _vector_ranking(
    db: AsyncSession, tenant_id: uuid.UUID, query: str, embedder: Embedder
) -> list[uuid.UUID]:
    """Exact cosine over the tenant's chunks. See docs/ARCHITECTURE.md for when to add ANN."""
    rows = (
        await db.execute(
            select(RunbookChunk.id, RunbookChunk.embedding).where(
                RunbookChunk.tenant_id == tenant_id, RunbookChunk.embedder == embedder.name
            )
        )
    ).all()
    if not rows:
        return []
    matrix = np.stack([from_bytes(r.embedding) for r in rows])
    scores = matrix @ (await embedder.embed([query]))[0]
    order = np.argsort(-scores, kind="stable")[:POOL]
    return [rows[i].id for i in order if scores[i] > 0]


def fuse(rankings: list[list[uuid.UUID]]) -> list[tuple[uuid.UUID, float]]:
    """Reciprocal rank fusion. Uses positions only, so the two score scales never need mixing."""
    scores: dict[uuid.UUID, float] = {}
    for ranking in rankings:
        for position, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1 / (RRF_K + position)
    return sorted(scores.items(), key=lambda pair: (-pair[1], str(pair[0])))


async def search(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    query: str,
    embedder: Embedder,
    *,
    limit: int = 5,
    mode: Mode = "hybrid",
) -> list[Chunk]:
    query = query[:2000]
    rankings = []
    if mode in ("hybrid", "text"):
        rankings.append(await _text_ranking(db, tenant_id, query))
    if mode in ("hybrid", "vector"):
        rankings.append(await _vector_ranking(db, tenant_id, query, embedder))
    top = fuse(rankings)[:limit]
    if not top:
        return []
    vector = (await embedder.embed([query]))[0]

    def similarity(chunk: RunbookChunk) -> float:
        if chunk.embedder != embedder.name:
            return 0.0  # indexed by another model; re-index to compare
        return float(from_bytes(chunk.embedding) @ vector)

    rows = await db.execute(
        select(RunbookChunk, Runbook.title)
        .join(Runbook, Runbook.id == RunbookChunk.runbook_id)
        .where(RunbookChunk.tenant_id == tenant_id, RunbookChunk.id.in_([i for i, _ in top]))
    )
    found = {chunk.id: (chunk, title) for chunk, title in rows}
    return [
        Chunk(
            c.id,
            c.runbook_id,
            title,
            c.heading.removeprefix(f"{title}: "),
            c.content,
            score,
            similarity(c),
        )
        for chunk_id, score in top
        if chunk_id in found
        for c, title in [found[chunk_id]]
    ]


async def find_runbooks(
    db: AsyncSession, tenant_id: uuid.UUID, query: str, embedder: Embedder
) -> list[Chunk]:
    """Evidence for an analysis: relevant chunks only, best first. Often the right answer is [].

    Someone searching can ignore a poor match. An analysis cannot, and wrong steps in an
    outage are worse than none. The best runbook is returned whole, because the section that
    describes the symptom is rarely the one that says what to do.
    """
    hits = await search(db, tenant_id, query, embedder)
    hits = [h for h in hits if h.similarity >= embedder.min_similarity]
    if not hits:
        return []
    best = hits[0]
    siblings = await db.execute(
        select(RunbookChunk)
        .where(
            RunbookChunk.tenant_id == tenant_id,
            RunbookChunk.runbook_id == best.runbook_id,
            RunbookChunk.id.not_in([h.id for h in hits]),
        )
        .order_by(RunbookChunk.ord)
        .limit(8)
    )
    prefix = f"{best.runbook_title}: "
    return hits + [
        Chunk(
            c.id, c.runbook_id, best.runbook_title, c.heading.removeprefix(prefix), c.content, 0.0
        )
        for c in siblings.scalars()
    ]
