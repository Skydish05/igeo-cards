"""The Today screen: what's waiting for the user now."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select

from app.deps import CurrentUser, DbSession, Now, get_storage
from app.models import Photo, UserCard
from app.schemas import HuntWord, TodayOut
from app.services.hunt import found_today, todays_words
from app.services.limits import day_start
from app.services.storage import PhotoStorage
from app.services.streak import active_days, streak_length, this_week
from app.templating import templates, wants_html

DUE_PHOTOS = 3

router = APIRouter(tags=["today"])


@router.get("/today", response_model=TodayOut)
def today(
    request: Request,
    user: CurrentUser,
    db: DbSession,
    now: Now,
    storage: Annotated[PhotoStorage, Depends(get_storage)],
) -> TodayOut | Response:
    # One pass over the user's cards, which the (user_id, next_review_at) index
    # serves. Separate from GET /review/next, which also loads a card to show.
    counts = db.execute(
        select(
            func.count(),
            func.count().filter(UserCard.next_review_at <= now),
            func.min(UserCard.next_review_at),
        ).where(UserCard.user_id == user.id)
    ).one()
    due_thumbs = db.scalars(
        select(Photo.thumb_key)
        .join(UserCard, UserCard.photo_id == Photo.id)
        .where(
            UserCard.user_id == user.id,
            UserCard.next_review_at <= now,
            Photo.thumb_key.is_not(None),
        )
        # The order Review asks in, so these are the next ones up.
        .order_by(UserCard.next_review_at, UserCard.id)
        .limit(DUE_PHOTOS)
    )
    words = todays_words(db, now)
    found = found_today(db, user.id, words, now)
    hunt = [
        HuntWord(
            word_id=word.id,
            label_en=word.label_en,
            korean=word.korean,
            romanization=word.romanization,
            found=word.id in found,
            # The original, not the card's copy: that one may show an older photo
            # of the same thing, and today's original can't have expired yet.
            photo_url=storage.link(found[word.id].s3_key) if word.id in found else None,
        )
        for word in words
    ]
    days, date_today = active_days(db, user.id), day_start(now).date()
    result = TodayOut(
        hunt=sorted(hunt, key=lambda word: not word.found),
        due_photos=[link for key in due_thumbs if (link := storage.link(key))],
        streak=streak_length(days, date_today),
        week=this_week(days, date_today),
        card_count=counts[0],
        due_count=counts[1],
        next_due_at=counts[2],
    )
    if wants_html(request):
        return templates.TemplateResponse(request, "_today.html", {"today": result, "now": now})
    return result
