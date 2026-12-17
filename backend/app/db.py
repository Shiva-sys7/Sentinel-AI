from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings

_engine: AsyncEngine | None = None
_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        s = get_settings()
        _engine = create_async_engine(
            s.database_url,
            pool_size=s.db_pool_size,
            max_overflow=s.db_max_overflow,
            pool_pre_ping=True,
        )
    return _engine


def session_factory() -> async_sessionmaker[AsyncSession]:
    global _factory
    if _factory is None:
        _factory = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _factory


async def dispose() -> None:
    global _engine, _factory
    if _engine is not None:
        await _engine.dispose()
    _engine = _factory = None


async def get_db() -> AsyncIterator[AsyncSession]:
    """One transaction per request. Commits when the handler returns, rolls back on error.

    Used with Depends(..., scope="function") so the commit happens BEFORE the response is
    sent; otherwise a client could see a 200 for a write that then failed to commit.
    """
    async with session_factory()() as session, session.begin():
        yield session


def raw_dsn() -> str:
    """DSN for plain asyncpg, which LISTEN needs (it holds a dedicated connection)."""
    return get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://")
