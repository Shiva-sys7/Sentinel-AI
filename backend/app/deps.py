from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.embeddings import Embedder
from app.db import get_db
from app.models import ApiKey, Role, User, UserSession
from app.security import hash_token

COOKIE = "sentinel_session"

Db = Annotated[AsyncSession, Depends(get_db, scope="function")]


async def user_for_token(db: AsyncSession, token: str | None) -> User | None:
    if not token:
        return None
    result = await db.execute(
        select(User)
        .join(UserSession, UserSession.user_id == User.id)
        .where(
            UserSession.token_hash == hash_token(token), UserSession.expires_at > datetime.now(UTC)
        )
    )
    return result.scalar_one_or_none()


async def current_user(request: Request, db: Db) -> User:
    # Cross-site pages cannot add a custom header without a CORS preflight, which we never
    # allow. Together with SameSite=Strict this blocks CSRF.
    if request.method not in ("GET", "HEAD") and not request.headers.get("x-requested-with"):
        raise HTTPException(403, "Missing X-Requested-With header")
    user = await user_for_token(db, request.cookies.get(COOKIE))
    if user is None:
        raise HTTPException(401, "Sign in to continue")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def require(role: Role) -> Callable[..., object]:
    async def check(user: CurrentUser) -> User:
        if Role(user.role).rank < role.rank:
            raise HTTPException(403, f"This needs the {role} role")
        return user

    return check


Responder = Annotated[User, Depends(require(Role.responder))]
Admin = Annotated[User, Depends(require(Role.admin))]


@dataclass(frozen=True, slots=True)
class Sender:
    key_id: UUID
    tenant_id: UUID


async def api_key_sender(db: Db, authorization: Annotated[str, Header()] = "") -> Sender:
    scheme, _, secret = authorization.partition(" ")
    if scheme.lower() == "bearer" and secret:
        row = (
            await db.execute(
                select(ApiKey.id, ApiKey.tenant_id).where(
                    ApiKey.key_hash == hash_token(secret.strip()), ApiKey.revoked_at.is_(None)
                )
            )
        ).one_or_none()
        if row:
            return Sender(row.id, row.tenant_id)
    raise HTTPException(401, "Invalid API key", headers={"WWW-Authenticate": "Bearer"})


AlertSender = Annotated[Sender, Depends(api_key_sender)]


def get_embedder(request: Request) -> Embedder:
    embedder: Embedder = request.app.state.embedder
    return embedder


EmbedderDep = Annotated[Embedder, Depends(get_embedder)]
