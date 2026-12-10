import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import Settings, get_settings
from app.deps import CurrentUser, DbSession, Now
from app.models import User
from app.schemas import LoginRequest, MeOut, RegisterRequest, TokenResponse, UserOut
from app.security import DUMMY_HASH, create_access_token, hash_password, verify_password
from app.services.limits import seconds_until_reset, signups_today

# /me lives here too: it's the one route that only needs the auth dependency.
router = APIRouter(tags=["auth"])


@router.post(
    "/auth/register",
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {"description": "Registration is closed, or the invite code is wrong"},
        429: {"description": "Today's sign-ups across everyone are used up"},
    },
)
def register(
    body: RegisterRequest,
    db: DbSession,
    settings: Annotated[Settings, Depends(get_settings)],
    now: Now,
) -> UserOut:
    # The kill switch for signup spam. Existing users can still log in, and
    # Google sign-in (phase 4) has to check the same flags and caps.
    if not settings.registration_open:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is closed")
    if settings.registration_invite_code is not None:
        expected = settings.registration_invite_code.get_secret_value().encode()
        given = (body.invite_code or "").encode()
        # Constant time, so response timing doesn't reveal how much of a guess
        # was right. One message for a missing and a wrong code.
        if not hmac.compare_digest(given, expected):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "A valid invite code is needed")
    # Two simultaneous sign-ups can both pass this check, so the cap can be
    # exceeded by a request or two; it bounds abuse, it isn't an exact count.
    if signups_today(db, now) >= settings.global_daily_signups:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "No more new accounts today. Please try again tomorrow.",
            headers={"Retry-After": str(seconds_until_reset(now))},
        )
    user = User(email=body.email, password_hash=hash_password(body.password))
    db.add(user)
    # Let the unique constraint decide instead of SELECT-then-INSERT: two
    # simultaneous sign-ups could both pass the SELECT, but only one INSERT wins.
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "uq_users_email" not in str(exc.orig):
            raise
        raise HTTPException(status.HTTP_409_CONFLICT, "Email is already registered") from None
    return UserOut.model_validate(user)


@router.post("/auth/login")
def login(body: LoginRequest, db: DbSession) -> TokenResponse:
    user = db.scalar(select(User).where(User.email == body.email))
    # Hash even when the email is unknown so both failures take the same time.
    password_ok = verify_password(user.password_hash if user else DUMMY_HASH, body.password)
    if user is None or not password_ok:
        # Same response for unknown email and wrong password: no account enumeration.
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return TokenResponse(access_token=create_access_token(user.id))


@router.get("/me")
def me(user: CurrentUser) -> MeOut:
    return MeOut(email=user.email)
