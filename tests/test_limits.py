from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import LlmCall, LlmPurpose, Photo, User
from app.services.limits import (
    DAY_ZONE,
    day_start,
    gemini_available,
    gemini_calls_today,
    seconds_until_reset,
    upload_limit,
    uploads_today,
)

# 23:59:59 on 2026-12-10 in Seoul (UTC+9) is 14:59:59 UTC.
JUST_BEFORE_MIDNIGHT = datetime(2026, 12, 10, 14, 59, 59, tzinfo=UTC)
JUST_AFTER_MIDNIGHT = JUST_BEFORE_MIDNIGHT + timedelta(seconds=2)


def test_the_day_starts_at_midnight_seoul_time():
    assert day_start(JUST_BEFORE_MIDNIGHT) == datetime(2026, 12, 10, tzinfo=DAY_ZONE)
    assert day_start(JUST_AFTER_MIDNIGHT) == datetime(2026, 12, 11, tzinfo=DAY_ZONE)
    # The same instant in UTC: the Seoul day began at 15:00 UTC the day before.
    assert day_start(JUST_BEFORE_MIDNIGHT) == datetime(2026, 12, 9, 15, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (JUST_BEFORE_MIDNIGHT, 1),
        (JUST_BEFORE_MIDNIGHT - timedelta(minutes=1), 61),
        (JUST_AFTER_MIDNIGHT, 24 * 3600 - 1),
        # A fraction of a second left still means "retry in 1 s", never 0.
        (JUST_BEFORE_MIDNIGHT + timedelta(milliseconds=999), 1),
    ],
)
def test_seconds_until_reset(now: datetime, expected: int):
    assert seconds_until_reset(now) == expected


def make_user(db: Session, email: str = "learner@example.com", **fields) -> User:
    user = User(email=email, password_hash="not-a-real-hash", **fields)
    db.add(user)
    db.flush()
    return user


def add_photo(db: Session, user: User, created_at: datetime) -> None:
    db.add(
        Photo(
            user_id=user.id,
            s3_key=f"photos/{user.id}/{created_at.timestamp()}.jpg",
            model_used="test",
            latency_ms=1,
            created_at=created_at,
        )
    )
    db.flush()


def test_uploads_today_counts_only_this_users_photos_since_seoul_midnight(db_session: Session):
    user = make_user(db_session)
    other = make_user(db_session, "other@example.com")
    add_photo(db_session, user, JUST_BEFORE_MIDNIGHT - timedelta(hours=1))
    add_photo(db_session, user, JUST_BEFORE_MIDNIGHT)
    add_photo(db_session, other, JUST_BEFORE_MIDNIGHT)

    assert uploads_today(db_session, user.id, JUST_BEFORE_MIDNIGHT) == 2
    # Two seconds later it's a new day in Seoul, and yesterday's photos are free.
    assert uploads_today(db_session, user.id, JUST_AFTER_MIDNIGHT) == 0


def test_upload_limit_uses_the_setting_unless_the_user_has_an_override(db_session: Session):
    settings = get_settings().model_copy(update={"user_daily_uploads": 30})

    assert upload_limit(make_user(db_session), settings) == 30
    assert upload_limit(make_user(db_session, "vip@example.com", daily_quota=100), settings) == 100
    # 0 is a real override (blocks uploads), not "unset".
    assert upload_limit(make_user(db_session, "paused@example.com", daily_quota=0), settings) == 0


def add_llm_call(db: Session, created_at: datetime, ok: bool = True) -> None:
    db.add(
        LlmCall(
            purpose=LlmPurpose.SENTENCE,
            model="gemini-test",
            latency_ms=500,
            ok=ok,
            created_at=created_at,
        )
    )
    db.flush()


def test_gemini_calls_today_counts_every_users_calls_including_failures(db_session: Session):
    add_llm_call(db_session, JUST_BEFORE_MIDNIGHT - timedelta(days=1))  # yesterday
    add_llm_call(db_session, JUST_BEFORE_MIDNIGHT - timedelta(hours=2))
    add_llm_call(db_session, JUST_BEFORE_MIDNIGHT, ok=False)

    assert gemini_calls_today(db_session, JUST_BEFORE_MIDNIGHT) == 2
    assert gemini_calls_today(db_session, JUST_AFTER_MIDNIGHT) == 0


@pytest.mark.parametrize(
    ("enabled", "cap", "calls_today", "available"),
    [
        (True, 2, 1, True),
        (True, 2, 2, False),  # the cap is reached at exactly `cap` calls
        (True, 0, 0, False),  # a cap of 0 blocks Gemini without the switch
        (False, 500, 0, False),  # the kill switch beats a fresh cap
    ],
)
def test_gemini_available(
    db_session: Session, enabled: bool, cap: int, calls_today: int, available: bool
):
    for _ in range(calls_today):
        add_llm_call(db_session, JUST_BEFORE_MIDNIGHT)
    settings = get_settings().model_copy(
        update={"gemini_enabled": enabled, "gemini_daily_cap": cap}
    )

    assert gemini_available(db_session, settings, JUST_BEFORE_MIDNIGHT) is available
