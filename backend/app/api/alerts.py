from fastapi import APIRouter, HTTPException

from app.config import get_settings
from app.deps import AlertSender, Db
from app.ingest import ingest
from app.observability import ALERTS_INGESTED
from app.ratelimit import take
from app.schemas import AlertBatchIn, IngestOut

router = APIRouter(prefix="/v1/alerts", tags=["alerts"])


@router.post("/batch", status_code=202)
async def ingest_batch(body: AlertBatchIn, sender: AlertSender, db: Db) -> IngestOut:
    """Accepts up to 500 alerts. 202 means stored durably; grouping happens in the worker."""
    s = get_settings()
    if not await take(
        f"ingest:{sender.tenant_id}",
        cost=len(body.alerts),
        rate=s.ingest_rate_per_second,
        burst=s.ingest_burst,
    ):
        raise HTTPException(429, "Alert rate limit reached", headers={"Retry-After": "1"})
    accepted = await ingest(db, sender.tenant_id, list(body.alerts))
    duplicates = len(body.alerts) - accepted
    ALERTS_INGESTED.labels("accepted").inc(accepted)
    ALERTS_INGESTED.labels("duplicate").inc(duplicates)
    return IngestOut(accepted=accepted, duplicates=duplicates)
