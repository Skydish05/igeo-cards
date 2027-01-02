"""Pydantic request/response models for the JSON API."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, EmailStr, Field

from app.models import FeedbackReason

# Lowercased so "A@x.com" and "a@x.com" are one account: the unique constraint
# on users.email is case-sensitive.
Email = Annotated[EmailStr, AfterValidator(str.lower)]


class RegisterRequest(BaseModel):
    email: Email
    # The upper bound stops a multi-megabyte "password" from making the server
    # spend CPU and memory hashing it.
    password: str = Field(min_length=8, max_length=128)
    # Required when REGISTRATION_INVITE_CODE is set; checked in the router so a
    # wrong or missing code gets the same 403.
    invite_code: str | None = Field(default=None, max_length=128)


class LoginRequest(BaseModel):
    email: Email
    # No min_length here: a too-short password should be a plain 401, not a 422
    # that hints at the password rules.
    password: str = Field(max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str


class MeOut(BaseModel):
    email: str


class HuntProgress(BaseModel):
    found: int
    total: int


class CardOut(BaseModel):
    card_id: int
    # For GET /words/{word_id}/sentence, which writes the sentence if it's missing.
    word_id: int
    label_en: str
    korean: str
    romanization: str
    # None for a word Gemini proposed: the admin sets the level at review.
    topik_level: int | None
    # None until GET /words/{word_id}/sentence has written it: the card doesn't
    # wait for the sentence (the slowest LLM call).
    example: str | None
    # Its English translation, hidden on the page until tapped.
    example_en: str | None
    # The model's raw score for this label. Returned for clients and debugging but
    # not shown on the page: SigLIP scores are independent probabilities, so a
    # correct guess can score 0.01 and would read as "1% sure". None when the user
    # picked the word after "Couldn't recognize this", or Gemini named it: no
    # SigLIP score applies to that word.
    confidence: float | None
    # The photo this card was made from, so "this is wrong" can point at the
    # exact photo and guess (the evaluation dataset), not just the word.
    photo_id: int
    # A word Gemini proposed that no admin has reviewed yet (rule 1): shown with
    # a badge, since its Korean hasn't been checked by a person.
    unverified: bool = False
    # Set when this photo found one of today's hunt words.
    hunt: HuntProgress | None = None


class DeckCard(BaseModel):
    """A card as the deck shows it: the word plus the user's Leitner state."""

    card_id: int
    word_id: int
    label_en: str
    korean: str
    romanization: str
    topik_level: int | None
    # Nullable like words.example: not written yet, or voided by a vocabulary
    # fix; the card is still listed meanwhile.
    example: str | None
    example_en: str | None
    unverified: bool = False
    # A link to the user's photo that works for up to an hour. None for a card
    # whose picture is gone or not copied yet: clients show the word alone.
    photo_url: str | None
    # For "this is wrong", as in CardOut. None once the photo's row is gone.
    photo_id: int | None
    box: int
    next_review_at: datetime
    created_at: datetime


class SentenceOut(BaseModel):
    """A word's example sentence. Both None means "coming later": Gemini is off,
    today's cap is used up, or the call failed; asking again later retries."""

    word_id: int
    example: str | None
    example_en: str | None


class CardList(BaseModel):
    items: list[DeckCard]
    # The full count (not just this page), so a client can show "12 cards" and
    # know when to stop paging.
    total: int


class ReviewNext(BaseModel):
    # None when nothing is due; the client then shows next_due_at instead.
    card: DeckCard | None
    due_count: int
    # When the soonest card becomes due; None only for an empty deck.
    next_due_at: datetime | None


class HuntWord(BaseModel):
    """One of today's three things to find."""

    word_id: int
    label_en: str
    korean: str
    romanization: str
    found: bool
    # A link to the photo that found it, as in DeckCard. None until it's found.
    photo_url: str | None


class WeekDay(BaseModel):
    day: date
    # Whether the user did something that day.
    active: bool
    is_today: bool


class TodayOut(BaseModel):
    """What the Today screen shows."""

    # Found ones first. Empty only if no word is marked for the hunt.
    hunt: list[HuntWord]
    # Links to the photos of the first few due cards.
    due_photos: list[str]
    # Days in a row, up to today or, if nothing has happened yet today, yesterday.
    streak: int
    # Monday to Sunday of the current week.
    week: list[WeekDay]
    card_count: int
    due_count: int
    # When the soonest card becomes due; None only for an empty deck.
    next_due_at: datetime | None


class ReviewAnswer(BaseModel):
    correct: bool


class ReviewResult(BaseModel):
    card_id: int
    box: int
    next_review_at: datetime
    times_correct: int
    times_wrong: int


def _blank_to_none(value: object) -> object:
    # The page's form always sends the note field; an empty or whitespace-only
    # note means "no note", stored as NULL rather than "".
    if isinstance(value, str) and not value.strip():
        return None
    return value


class FeedbackIn(BaseModel):
    photo_id: int
    reason: FeedbackReason
    # Capped: free text from users ends up in an eval spreadsheet, not an essay.
    note: Annotated[
        Annotated[str, Field(max_length=500)] | None, BeforeValidator(_blank_to_none)
    ] = None


class FeedbackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    photo_id: int | None
    word_id: int | None
    reason: FeedbackReason
    note: str | None


class Candidate(BaseModel):
    """One of the model's top guesses, with its vocabulary entry for display."""

    label_en: str
    korean: str
    romanization: str
    score: float


class UnrecognizedOut(BaseModel):
    """422 body when the top score is too low to trust: no card was made."""

    detail: str
    # The stored photo, so the client can send the user's pick to
    # POST /photos/{photo_id}/label without uploading it again.
    photo_id: int
    candidates: list[Candidate]


class LabelIn(BaseModel):
    label_en: str = Field(max_length=100)
