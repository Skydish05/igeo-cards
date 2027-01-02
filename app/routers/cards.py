import logging
from typing import Annotated

import anyio.from_thread
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, contains_eager, joinedload

from app.config import Settings, get_settings
from app.deps import CurrentUser, DbSession, Now, get_llm, get_recognizer, get_storage
from app.models import LlmPurpose, Photo, PhotoRoute, UserCard, Word, WordStatus
from app.schemas import (
    Candidate,
    CardList,
    CardOut,
    DeckCard,
    HuntProgress,
    LabelIn,
    UnrecognizedOut,
)
from app.services.cache import find_or_create_proposed_word, normalize_label
from app.services.card_generator import LLMClient, LLMError
from app.services.hunt import progress_with
from app.services.images import MAX_UPLOAD_BYTES, ImageError, prepare_upload
from app.services.limits import (
    all_uploads_today,
    fallback_allowed,
    seconds_until_reset,
    upload_limit,
    uploads_today,
)
from app.services.llm_calls import RecordingClient, save_calls
from app.services.recognizer import Recognition, RecognitionError, Recognizer
from app.services.storage import PhotoStorage, StorageError
from app.services.thumbnails import delete_thumbnail, save_thumbnail
from app.services.vision import VisionError, identify_object
from app.templating import templates, wants_html

logger = logging.getLogger(__name__)

router = APIRouter(tags=["cards"])

# Gemini gets all of Recognition.candidates (10); a person picks from 3.
PICKER_SIZE = 3


def to_deck_card(card: UserCard, storage: PhotoStorage) -> DeckCard:
    """Shared by the deck and the review routes, so both show a card the same way."""
    # The lasting copy, not the original: that one expires after 30 days.
    thumb_key = card.photo.thumb_key if card.photo else None
    return DeckCard(
        card_id=card.id,
        word_id=card.word.id,
        label_en=card.word.label_en,
        korean=card.word.korean,
        romanization=card.word.romanization,
        topik_level=card.word.topik_level,
        example=card.word.example,
        example_en=card.word.example_en,
        unverified=card.word.status == WordStatus.UNVERIFIED,
        photo_url=storage.link(thumb_key) if thumb_key else None,
        photo_id=card.photo_id,
        box=card.box,
        next_review_at=card.next_review_at,
        created_at=card.created_at,
    )


def _add_to_deck(db: Session, user_id: int, word_id: int, photo_id: int) -> tuple[int, bool]:
    """Return (card id, created). A second photo of the same object reuses the card."""
    # ON CONFLICT DO NOTHING instead of SELECT-then-INSERT, for the same race
    # reason as registration: a double-tapped upload sends two requests at once.
    card_id = db.scalar(
        insert(UserCard)
        .values(user_id=user_id, word_id=word_id, photo_id=photo_id)
        .on_conflict_do_nothing(index_elements=[UserCard.user_id, UserCard.word_id])
        .returning(UserCard.id)
    )
    if card_id is not None:
        return card_id, True
    existing = select(UserCard.id).where(UserCard.user_id == user_id, UserCard.word_id == word_id)
    return db.scalars(existing).one(), False


def _save_photo(
    db: Session,
    storage: PhotoStorage,
    user_id: int,
    jpeg: bytes,
    recognition: Recognition,
    word_id: int | None,
    route: PhotoRoute | None,
    vlm: tuple[str, int] | None = None,
) -> tuple[Photo, int | None, bool]:
    """Upload, record the photo, and add its word to the deck when there is one.

    Returns (photo, card id or None, created). word_id is None for a photo the
    model couldn't recognize: it's still stored, as an evaluation example and so
    the user can pick its word without uploading again.
    `vlm` is (Gemini model, its total latency in ms) when the fallback ran. The
    latency always includes it; the photo records the Gemini model only when
    Gemini named the word, and SigLIP's otherwise (its confidence is SigLIP's).
    """
    try:
        s3_key = storage.put_photo(user_id, jpeg)
    except StorageError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Photo storage failed") from exc
    try:
        photo = Photo(
            user_id=user_id,
            s3_key=s3_key,
            word_id=word_id,
            # SigLIP's top score even on the fallback path: the eval's threshold
            # sweep needs it for every photo.
            confidence=recognition.confidence,
            model_used=vlm[0] if vlm and word_id is not None else recognition.model_id,
            latency_ms=recognition.latency_ms + (vlm[1] if vlm else 0),
            route=route,
        )
        db.add(photo)
        db.flush()  # assigns photo.id for the card row
        card_id, created = (
            _add_to_deck(db, user_id, word_id, photo.id) if word_id is not None else (None, False)
        )
        db.commit()
    except Exception:
        # The DB rows didn't land, so the uploaded photo would be unreferenced.
        db.rollback()
        storage.delete(s3_key)
        raise
    return photo, card_id, created


def _card_response(
    request: Request,
    response: Response,
    card: CardOut,
    created: bool,
) -> CardOut | Response:
    card_status = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    if wants_html(request):
        return templates.TemplateResponse(
            request, "_card.html", {"card": card, "created": created}, status_code=card_status
        )
    response.status_code = card_status
    return card


def _verified_words(db: Session, labels: list[str]) -> dict[str, Word]:
    """Verified words by their exact label_en, as the recognizer returns them.
    Rule 1: vocabulary fields always come from the words table."""
    rows = db.scalars(
        select(Word).where(Word.label_en.in_(labels), Word.status == WordStatus.VERIFIED)
    )
    return {word.label_en: word for word in rows}


def _card_out(
    word: Word,
    card_id: int,
    photo: Photo,
    confidence: float | None,
    hunt: HuntProgress | None,
) -> CardOut:
    return CardOut(
        card_id=card_id,
        word_id=word.id,
        label_en=word.label_en,
        korean=word.korean,
        romanization=word.romanization,
        topik_level=word.topik_level,
        # Often None for a new word: the page asks GET /words/{id}/sentence.
        example=word.example,
        example_en=word.example_en,
        confidence=confidence,
        photo_id=photo.id,
        unverified=word.status == WordStatus.UNVERIFIED,
        hunt=hunt,
    )


def _unrecognized_response(
    request: Request, db: Session, photo: Photo, recognition: Recognition
) -> Response:
    guesses = recognition.candidates[:PICKER_SIZE]
    words = _verified_words(db, [label for label, _ in guesses])
    unrecognized = UnrecognizedOut(
        detail="Couldn't recognize this object",
        photo_id=photo.id,
        candidates=[
            Candidate(
                label_en=word.label_en,
                korean=word.korean,
                romanization=word.romanization,
                score=score,
            )
            for label, score in guesses
            # Skipped rather than failing: a word un-verified since its
            # embedding was searched just isn't offered.
            if (word := words.get(label)) is not None
        ],
    )
    # 422, not 200: nothing was created, and a client that only handles
    # success must not mistake this for a card.
    if wants_html(request):
        return templates.TemplateResponse(
            request, "_unrecognized.html", {"result": unrecognized}, status_code=422
        )
    return JSONResponse(unrecognized.model_dump(), status_code=422)


def _identify_with_gemini(
    db: Session,
    jpeg: bytes,
    recognition: Recognition,
    llm: LLMClient,
    user_id: int,
) -> tuple[Word | None, int]:
    """The vision fallback. Returns (the word or None, Gemini's total latency in
    ms). A "new" answer has its word found or created here.

    None means "show the picker": Gemini was unsure, kept failing validation,
    was unreachable, or proposed a label rejected at review. A Gemini problem
    never fails the upload; the photo is still stored for the user to label.
    """
    # End the read transaction before the slow call, so no connection sits
    # idle in a transaction while Gemini answers.
    db.commit()
    recorder = RecordingClient(llm)
    labels = [label for label, _ in recognition.candidates]
    try:
        answer = anyio.from_thread.run(identify_object, jpeg, labels, recorder)
    except (VisionError, LLMError) as exc:
        logger.warning("vision fallback gave no answer: %s", exc)
        answer = None
    finally:
        # Every attempt was a billed request; both daily limits count them.
        save_calls(db, recorder.calls, LlmPurpose.VISION, user_id)
        db.commit()
    latency_ms = sum(call.latency_ms for call in recorder.calls)

    if answer is None or answer.answer == "unsure":
        return None, latency_ms
    if answer.answer == "candidate":
        # Validated to be one of the candidates, in the candidate's own spelling.
        return _verified_words(db, [answer.label_en]).get(answer.label_en), latency_ms
    # A "new" object may still be a known word (just not among this photo's
    # candidates): the lookup finds that row instead of making a copy.
    word = find_or_create_proposed_word(db, answer.label_en, answer.korean, answer.romanization)
    db.commit()
    return word, latency_ms


# A plain `def`: SQLAlchemy and boto3 are sync, so FastAPI runs this in a worker
# thread and blocking calls don't stall the event loop. The trade-off is that the
# vision fallback holds that thread while Gemini answers. The example sentence
# is not written here: the page asks GET /words/{id}/sentence afterwards.
@router.post(
    "/cards/from-photo",
    status_code=status.HTTP_201_CREATED,
    # Explicit because the return annotation includes Response (the HTMX
    # fragment), which FastAPI can't turn into a schema; /docs still shows CardOut.
    response_model=CardOut,
    responses={
        200: {"description": "This object is already in the deck; the existing card"},
        # Documented so /docs readers know why the same route can return HTML.
        201: {"description": "New card (an HTML fragment when sent with HX-Request: true)"},
        400: {"description": "Not a JPEG, PNG or WebP image"},
        413: {"description": "File larger than 5 MB"},
        429: {"description": "Daily photo limit reached; Retry-After says when it resets"},
        422: {
            "model": UnrecognizedOut,
            "description": "Top score below RECOGNITION_MIN_SCORE and the Gemini fallback "
            "couldn't name it (or isn't allowed today): no card; pick a word with "
            "POST /photos/{photo_id}/label",
        },
        502: {"description": "Model service or storage failure"},
    },
)
def create_card_from_photo(
    file: UploadFile,
    request: Request,
    user: CurrentUser,
    db: DbSession,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    recognizer: Annotated[Recognizer, Depends(get_recognizer)],
    storage: Annotated[PhotoStorage, Depends(get_storage)],
    llm: Annotated[LLMClient, Depends(get_llm)],
    now: Now,
) -> CardOut | Response:
    # First, before reading the file: a user over the limit costs one COUNT query.
    # Photos the model couldn't recognize count too: they used the model and S3.
    limit = upload_limit(user, settings)
    if uploads_today(db, user.id, now) >= limit:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"You've used all {limit} photos for today. The limit resets at midnight Korea time.",
            headers={"Retry-After": str(seconds_until_reset(now))},
        )
    # Then the cap across all users, which holds even with many accounts.
    if all_uploads_today(db, now) >= settings.global_daily_uploads:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Igeo Cards has reached today's photo limit. It resets at midnight Korea time.",
            headers={"Retry-After": str(seconds_until_reset(now))},
        )

    # Read one byte past the limit: enough to know the file is too big without
    # holding more of it. (Nginx's client_max_body_size will be the hard cap;
    # Starlette has already spooled the upload by the time this runs.)
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Photo must be 5 MB or smaller")
    try:
        jpeg = prepare_upload(data)
    except ImageError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    try:
        recognition = recognizer.recognize(jpeg, db)
    except RecognitionError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Object recognition failed") from exc

    # The zero-shot model always names *some* label from the list, even for an
    # object that isn't on it (a tire comes back as "car"). A low top score is
    # the signal for that. Then Gemini looks at the photo, if the limits allow;
    # if it can't name the object either, the user picks.
    route = PhotoRoute.FAST
    word = _verified_words(db, [recognition.label_en]).get(recognition.label_en)
    vlm: tuple[str, int] | None = None
    if recognition.confidence < settings.recognition_min_score:
        route, word = PhotoRoute.VLM, None
        if fallback_allowed(db, settings, user.id, now):
            word, vlm_ms = _identify_with_gemini(db, jpeg, recognition, llm, user.id)
            vlm = (llm.model, vlm_ms)
        if word is None:
            photo, _, _ = _save_photo(
                db, storage, user.id, jpeg, recognition, word_id=None, route=None, vlm=vlm
            )
            return _unrecognized_response(request, db, photo, recognition)
    elif word is None:
        # The recognizer only searches verified words, so this means the word
        # was un-verified between the search and this lookup.
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Recognized object is not in the vocabulary"
        )

    photo, card_id, created = _save_photo(
        db, storage, user.id, jpeg, recognition, word.id, route=route, vlm=vlm
    )
    if created:  # an existing card keeps its first photo, so this one needs no copy
        save_thumbnail(db, storage, photo, jpeg)
    # SigLIP's score only describes its own guess, not Gemini's.
    confidence = recognition.confidence if route == PhotoRoute.FAST else None
    hunt = progress_with(db, user.id, word.id, now)
    card = _card_out(word, card_id, photo, confidence, hunt)
    return _card_response(request, response, card, created)


@router.post(
    "/photos/{photo_id}/label",
    status_code=status.HTTP_201_CREATED,
    response_model=CardOut,
    responses={
        200: {"description": "This word is already in the deck; the existing card"},
        404: {"description": "No such photo for this user"},
        409: {"description": "This photo already has a word"},
        422: {"description": "The word isn't in the vocabulary"},
    },
)
def label_photo(
    photo_id: int,
    body: LabelIn,
    request: Request,
    response: Response,
    user: CurrentUser,
    db: DbSession,
    storage: Annotated[PhotoStorage, Depends(get_storage)],
    now: Now,
) -> CardOut | Response:
    """Make the card for a photo the model couldn't recognize, from the user's pick."""
    mine = select(Photo).where(Photo.id == photo_id, Photo.user_id == user.id)
    already_labeled = HTTPException(status.HTTP_409_CONFLICT, "This photo already has a word")
    photo = db.scalars(mine).first()
    # 404 for another user's photo too, so photo ids can't be probed.
    if photo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Photo not found")
    if photo.word_id is not None:
        raise already_labeled

    # Any verified word, not only the 3 guesses: the guesses are what the page
    # offers, but the rule that matters is rule 1 (words come from the words
    # table). Lowercased, so "ID Card" finds "ID card".
    word = db.scalar(
        select(Word).where(
            func.lower(Word.label_en) == normalize_label(body.label_en),
            Word.status == WordStatus.VERIFIED,
        )
    )
    if word is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unknown word")

    # Re-read under a row lock: a double-tapped pick sends two requests at once.
    # The lock makes the check-and-set atomic.
    photo = db.scalars(mine.with_for_update().execution_options(populate_existing=True)).one()
    if photo.word_id is not None:
        db.rollback()
        raise already_labeled
    photo.word_id = word.id
    # Marks the label as a person's, not a model's, so evaluation can tell them
    # apart (a user pick is closer to ground truth than to a model prediction).
    photo.route = PhotoRoute.USER
    card_id, created = _add_to_deck(db, user.id, word.id, photo.id)
    db.commit()
    if created:
        save_thumbnail(db, storage, photo)

    hunt = progress_with(db, user.id, word.id, now)
    card = _card_out(word, card_id, photo, confidence=None, hunt=hunt)
    return _card_response(request, response, card, created)


@router.get("/cards", response_model=CardList)
def list_cards(
    request: Request,
    user: CurrentUser,
    db: DbSession,
    now: Now,
    storage: Annotated[PhotoStorage, Depends(get_storage)],
    # Capped so one request can't pull a whole deck of thousands of cards.
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    box: Annotated[int | None, Query(ge=1, le=5)] = None,
) -> CardList | Response:
    # Offset paging rather than cursors: a personal deck is small (hundreds of
    # cards), so OFFSET stays cheap and the client can jump to any page.
    filters = [UserCard.user_id == user.id]
    if box is not None:
        filters.append(UserCard.box == box)
    total = db.scalar(select(func.count()).select_from(UserCard).where(*filters))
    rows = db.scalars(
        select(UserCard)
        .where(*filters)
        .join(UserCard.word)
        # Fill card.word from this JOIN, and card.photo from a second one;
        # otherwise each card lazy-loads both with its own queries (N+1).
        .options(contains_eager(UserCard.word), joinedload(UserCard.photo))
        # Newest first, with id as a tie-breaker so paging is stable when two
        # cards share a timestamp (one transaction, or a bulk import).
        .order_by(UserCard.created_at.desc(), UserCard.id.desc())
        .limit(limit)
        .offset(offset)
    )
    deck = CardList(
        items=[to_deck_card(card, storage) for card in rows],
        total=total,
    )
    if wants_html(request):
        next_offset = offset + limit if offset + limit < total else None
        context = {
            "deck": deck,
            "offset": offset,
            "limit": limit,
            "box": box,
            "next_offset": next_offset,
            # The request clock, so "due in 2 days" agrees with what review uses.
            "now": now,
        }
        return templates.TemplateResponse(request, "_deck.html", context)
    return deck


@router.get(
    "/cards/{card_id}",
    response_model=DeckCard,
    responses={404: {"description": "No such card in this user's deck"}},
)
def get_card(
    card_id: int,
    request: Request,
    user: CurrentUser,
    db: DbSession,
    now: Now,
    storage: Annotated[PhotoStorage, Depends(get_storage)],
) -> DeckCard | Response:
    mine = select(UserCard).where(UserCard.id == card_id, UserCard.user_id == user.id)
    card = db.scalars(mine).first()
    # 404 (not 403) for another user's card, as in review: ids can't be probed.
    if card is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Card not found")
    out = to_deck_card(card, storage)
    if wants_html(request):
        context = {"card": out, "from_deck": True, "now": now}
        return templates.TemplateResponse(request, "_card_screen.html", context)
    return out


@router.delete(
    "/cards/{card_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "No such card in this user's deck"}},
)
def remove_card(
    card_id: int,
    request: Request,
    user: CurrentUser,
    db: DbSession,
    storage: Annotated[PhotoStorage, Depends(get_storage)],
) -> Response:
    # Deletes the deck entry and its thumbnail. The photo row, the original (until
    # it expires) and any feedback stay: they're the evaluation record of what the
    # model got wrong.
    deleted = db.execute(
        delete(UserCard)
        .where(UserCard.id == card_id, UserCard.user_id == user.id)
        .returning(UserCard.photo_id)
    ).one_or_none()
    # 404 (not 403) for another user's card, as in review: ids can't be probed.
    if deleted is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Card not found")
    db.commit()
    # After the commit: if S3 fails, the card is still gone and the next
    # app.sync_thumbnails run deletes the leftover copy.
    if deleted.photo_id is not None:
        delete_thumbnail(db, storage, db.get_one(Photo, deleted.photo_id))
    if wants_html(request):
        # HTMX swaps nothing on a 204, so the page gets a short note to replace the card with.
        return templates.TemplateResponse(request, "_removed.html")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
