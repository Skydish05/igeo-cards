"""The streak: how many days in a row the user did something.

Counted from the dated rows each time, not kept in a counter: a counter needs a
job that resets it every night, and can drift from what really happened.
"""

from datetime import date, timedelta

from sqlalchemy import Date, cast, func, select
from sqlalchemy.orm import Session

from app.models import Photo, Review
from app.schemas import WeekDay
from app.services.limits import DAY_ZONE


def active_days(db: Session, user_id: int) -> set[date]:
    """The Seoul dates on which the user answered a review or took a photo that
    got a word. A photo nothing came of doesn't count."""
    # The database turns rows into dates, so years of answers arrive here as at
    # most one row per day.
    reviewed = select(cast(func.timezone(DAY_ZONE.key, Review.created_at), Date)).where(
        Review.user_id == user_id
    )
    photographed = select(cast(func.timezone(DAY_ZONE.key, Photo.created_at), Date)).where(
        Photo.user_id == user_id, Photo.word_id.is_not(None)
    )
    return set(db.scalars(reviewed.union(photographed)))


def streak_length(days: set[date], today: date) -> int:
    # A day that isn't over yet can't break the streak, so it may end yesterday.
    day = today if today in days else today - timedelta(days=1)
    length = 0
    while day in days:
        length += 1
        day -= timedelta(days=1)
    return length


def this_week(days: set[date], today: date) -> list[WeekDay]:
    monday = today - timedelta(days=today.weekday())
    week = [monday + timedelta(days=n) for n in range(7)]
    return [WeekDay(day=day, active=day in days, is_today=day == today) for day in week]
