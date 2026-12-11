"""Daily usage limits. Each one protects a different cost (docs/ARCHITECTURE.md section 5)."""

import math
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import LlmCall, LlmPurpose, Photo, User

# The testers are in Korea, so a "day" ends at midnight Seoul time for everyone.
# Korea has no daylight saving time, so every day is exactly 24 hours long.
DAY_ZONE = ZoneInfo("Asia/Seoul")


def day_start(now: datetime) -> datetime:
    """Midnight Seoul time at the start of the day `now` falls in."""
    return datetime.combine(now.astimezone(DAY_ZONE).date(), time.min, tzinfo=DAY_ZONE)


def seconds_until_reset(now: datetime) -> int:
    """For Retry-After: whole seconds until the next Seoul midnight, at least 1."""
    next_day = day_start(now) + timedelta(days=1)
    return max(1, math.ceil((next_day - now).total_seconds()))


def upload_limit(user: User, settings: Settings) -> int:
    # A per-user override (set by hand or, later, by an admin) beats the default.
    return user.daily_quota if user.daily_quota is not None else settings.user_daily_uploads


def uploads_today(db: Session, user_id: int, now: datetime) -> int:
    # A COUNT on the photos table's (user_id, created_at) index instead of a
    # counter table: nothing extra to keep in sync, and a user's day is at most
    # a few dozen rows.
    return db.scalar(
        select(func.count())
        .select_from(Photo)
        .where(Photo.user_id == user_id, Photo.created_at >= day_start(now))
    )


def all_uploads_today(db: Session, now: datetime) -> int:
    # No index on photos.created_at alone: at the global cap the table gains a
    # few hundred rows a day, so this scan stays small for the test period.
    return db.scalar(
        select(func.count()).select_from(Photo).where(Photo.created_at >= day_start(now))
    )


def signups_today(db: Session, now: datetime) -> int:
    return db.scalar(
        select(func.count()).select_from(User).where(User.created_at >= day_start(now))
    )


def gemini_calls_today(db: Session, now: datetime) -> int:
    # Every request counts, failed and retried ones too: each can be billed.
    return db.scalar(
        select(func.count()).select_from(LlmCall).where(LlmCall.created_at >= day_start(now))
    )


def fallbacks_today(db: Session, user_id: int, now: datetime) -> int:
    """The user's Gemini vision requests today, failed ones and retries included."""
    return db.scalar(
        select(func.count())
        .select_from(LlmCall)
        .where(
            LlmCall.user_id == user_id,
            LlmCall.purpose == LlmPurpose.VISION,
            LlmCall.created_at >= day_start(now),
        )
    )


def fallback_allowed(db: Session, settings: Settings, user_id: int, now: datetime) -> bool:
    """Whether a low-confidence photo may go to Gemini: the global cap and kill
    switch first, then the user's own daily fallback limit."""
    return (
        gemini_available(db, settings, now)
        and fallbacks_today(db, user_id, now) < settings.user_daily_fallbacks
    )


def gemini_available(db: Session, settings: Settings, now: datetime) -> bool:
    """False when Gemini is switched off or today's global cap is used up."""
    return settings.gemini_enabled and gemini_calls_today(db, now) < settings.gemini_daily_cap
