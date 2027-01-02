"""The daily hunt: three things to photograph today, the same for everyone.

"Found" isn't stored anywhere. It means the user has a photo from today with that
word, which the photos table already knows.
"""

import random
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import DailyHuntWord, HuntPlace, Photo, Word, WordStatus
from app.schemas import HuntProgress
from app.services.limits import day_start

# Two of the three can be found without going out, whatever the weather.
WORDS_PER_DAY = {HuntPlace.HOME: 2, HuntPlace.OUTSIDE: 1}
# A word rests this many days before it can be drawn again.
REST_DAYS = 7


def _draw(db: Session, day: date) -> list[int]:
    """Pick the day's word ids. Two calls for one day always pick the same ones."""
    rested = ~Word.id.in_(
        select(DailyHuntWord.word_id).where(
            DailyHuntWord.day >= day - timedelta(days=REST_DAYS), DailyHuntWord.day < day
        )
    )
    words = db.scalars(
        select(Word)
        .where(Word.hunt.is_not(None), Word.status == WordStatus.VERIFIED, rested)
        .order_by(Word.id)  # the same order for the same seed
    ).all()
    # Seeded by the date: when two people open the app first at the same moment,
    # both draw the same words, and the second insert has nothing to add.
    rng = random.Random(day.isoformat())
    drawn: list[int] = []
    for place, count in WORDS_PER_DAY.items():
        pool = [word.id for word in words if word.hunt is place]
        drawn += rng.sample(pool, min(count, len(pool)))
    return drawn


def todays_words(db: Session, now: datetime) -> list[Word]:
    """Today's hunt words, drawn by the day's first request (no nightly job)."""
    day = day_start(now).date()
    stored = (
        select(Word)
        .join(DailyHuntWord, DailyHuntWord.word_id == Word.id)
        .where(DailyHuntWord.day == day)
        .order_by(Word.id)
    )
    words = list(db.scalars(stored))
    if not words and (drawn := _draw(db, day)):
        rows = [{"day": day, "word_id": word_id} for word_id in drawn]
        db.execute(insert(DailyHuntWord).values(rows).on_conflict_do_nothing())
        db.commit()
        words = list(db.scalars(stored))
    return words


def found_today(db: Session, user_id: int, words: list[Word], now: datetime) -> dict[int, Photo]:
    """Word id -> the user's first photo of it today, for the words they've found.

    However the word was chosen, the picker included: there's nothing to win by
    cheating, and refusing a real umbrella the model missed would only annoy.
    """
    photos = db.scalars(
        select(Photo)
        .where(
            Photo.user_id == user_id,
            Photo.created_at >= day_start(now),
            Photo.word_id.in_([word.id for word in words]),
        )
        .order_by(Photo.created_at, Photo.id)
    )
    found: dict[int, Photo] = {}
    for photo in photos:
        found.setdefault(photo.word_id, photo)
    return found


def progress_with(db: Session, user_id: int, word_id: int, now: datetime) -> HuntProgress | None:
    """How far the user is, if `word_id` is one they found today; None otherwise."""
    words = todays_words(db, now)
    if all(word.id != word_id for word in words):
        return None
    found = found_today(db, user_id, words, now)
    # A photo from before midnight whose word is picked only now isn't today's.
    if word_id not in found:
        return None
    return HuntProgress(found=len(found), total=len(words))
