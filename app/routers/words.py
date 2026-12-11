"""Word routes: the example sentence, written on first request."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.config import Settings, get_settings
from app.deps import CurrentUser, DbSession, Now, get_llm
from app.schemas import SentenceOut
from app.services.card_generator import LLMClient
from app.services.limits import gemini_available
from app.services.sentences import ensure_sentence
from app.templating import templates, wants_html

router = APIRouter(tags=["words"])


# A plain `def`, like the photo route: the DB work runs in a worker thread, and
# ensure_sentence hands the LLM call back to the event loop.
@router.get(
    "/words/{word_id}/sentence",
    response_model=SentenceOut,
    responses={404: {"description": "No such word, or it was rejected at review"}},
)
def word_sentence(
    word_id: int,
    request: Request,
    user: CurrentUser,
    db: DbSession,
    llm: Annotated[LLMClient, Depends(get_llm)],
    settings: Annotated[Settings, Depends(get_settings)],
    now: Now,
) -> SentenceOut | Response:
    """The word's example sentence, written now if it has none. Always 200 for a
    word that exists: "not written yet" is a normal state, not an error, and the
    card it belongs to already exists."""
    # Any signed-in user, for any word: the vocabulary isn't private, and each
    # word is written at most once, inside the global daily Gemini cap.
    word = ensure_sentence(
        db,
        word_id,
        llm,
        user_id=user.id,
        llm_available=lambda: gemini_available(db, settings, now),
    )
    if word is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Word not found")
    sentence = SentenceOut(word_id=word.id, example=word.example, example_en=word.example_en)
    if wants_html(request):
        # fetch=False: if it's still missing, say "coming later" rather than
        # asking again in a loop.
        return templates.TemplateResponse(
            request, "_sentence.html", {"s": sentence, "fetch": False}
        )
    return sentence
