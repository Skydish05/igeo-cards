"""The Today screen: what's waiting for the user now."""

from fastapi import APIRouter, Request, Response
from sqlalchemy import func, select

from app.deps import CurrentUser, DbSession, Now
from app.models import UserCard
from app.schemas import TodayOut
from app.templating import templates, wants_html

router = APIRouter(tags=["today"])


@router.get("/today", response_model=TodayOut)
def today(request: Request, user: CurrentUser, db: DbSession, now: Now) -> TodayOut | Response:
    # One pass over the user's cards, which the (user_id, next_review_at) index
    # serves. Separate from GET /review/next, which also loads a card to show.
    counts = db.execute(
        select(
            func.count(),
            func.count().filter(UserCard.next_review_at <= now),
            func.min(UserCard.next_review_at),
        ).where(UserCard.user_id == user.id)
    ).one()
    result = TodayOut(card_count=counts[0], due_count=counts[1], next_due_at=counts[2])
    if wants_html(request):
        return templates.TemplateResponse(request, "_today.html", {"today": result, "now": now})
    return result
