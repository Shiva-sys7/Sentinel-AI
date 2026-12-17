from sqlalchemy import text

from app.db import session_factory

# Token bucket in one atomic statement, shared by every API replica. The row is only written
# when the request is allowed, so a rejected client cannot push its own recovery further out.
_TAKE = text("""
    INSERT INTO rate_buckets AS b (key, tokens, updated_at)
    VALUES (:key, CAST(:burst AS float8) - :cost, clock_timestamp())
    ON CONFLICT (key) DO UPDATE SET
        tokens = LEAST(:burst, b.tokens
                 + GREATEST(0, EXTRACT(EPOCH FROM clock_timestamp() - b.updated_at)) * :rate)
                 - :cost,
        updated_at = clock_timestamp()
    WHERE LEAST(:burst, b.tokens
          + GREATEST(0, EXTRACT(EPOCH FROM clock_timestamp() - b.updated_at)) * :rate) >= :cost
    RETURNING tokens
""")


async def take(key: str, *, cost: float, rate: float, burst: float) -> bool:
    """Takes `cost` tokens. Commits on its own so the row lock is held only for an instant."""
    if cost > burst:
        return False
    async with session_factory()() as db, db.begin():
        row = await db.execute(
            _TAKE,
            {"key": key, "cost": float(cost), "rate": float(rate), "burst": float(burst)},
        )
        return row.one_or_none() is not None
