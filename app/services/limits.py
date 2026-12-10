"""Daily usage limits. Each one protects a different cost (docs/ARCHITECTURE.md section 5)."""

import math
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Photo, User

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
