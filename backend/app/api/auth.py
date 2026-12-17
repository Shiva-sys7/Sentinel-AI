from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import delete, select

from app.config import get_settings
from app.deps import COOKIE, CurrentUser, Db
from app.models import Tenant, User, UserSession
from app.ratelimit import take
from app.schemas import LoginIn, MeOut, UserOut
from app.security import hash_token, new_token, verify_password

router = APIRouter(prefix="/v1/auth", tags=["auth"])


async def _me(db: Db, user: User) -> MeOut:
    tenant = await db.get_one(Tenant, user.tenant_id)
    return MeOut(
        user=UserOut.model_validate(user),
        tenant_name=tenant.name,
        demo_mode=get_settings().demo_mode,
    )


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response, db: Db) -> MeOut:
    s = get_settings()
    per_minute = s.login_attempts_per_minute
    client = request.client.host if request.client else "unknown"
    # Keyed on address AND account, so nobody can lock a colleague out from elsewhere.
    if not await take(
        f"login:{client}:{body.email}", cost=1, rate=per_minute / 60, burst=per_minute
    ):
        raise HTTPException(429, "Too many attempts. Wait a minute, then try again.")
    user = (await db.execute(select(User).where(User.email == body.email))).scalar_one_or_none()
    if not await verify_password(body.password, user.password_hash if user else None) or not user:
        raise HTTPException(401, "Email or password is incorrect")
    token = new_token()
    lifetime = timedelta(hours=s.session_hours)
    db.add(
        UserSession(
            token_hash=hash_token(token), user_id=user.id, expires_at=datetime.now(UTC) + lifetime
        )
    )
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(lifetime.total_seconds()),
        httponly=True,
        secure=s.cookie_secure,
        samesite="strict",
        path="/",
    )
    return await _me(db, user)


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response, db: Db, _: CurrentUser) -> None:
    await db.execute(
        delete(UserSession).where(UserSession.token_hash == hash_token(request.cookies[COOKIE]))
    )
    response.delete_cookie(COOKIE, path="/")


@router.get("/me")
async def me(user: CurrentUser, db: Db) -> MeOut:
    return await _me(db, user)
