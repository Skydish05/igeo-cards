"""ORM tables. Shared, cacheable content (words) is split from per-user state
(user_cards), so one generated card serves every user who photographs that object."""

import enum
from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    MetaData,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# SigLIP 2 base embeds images and text into 768 dimensions (text_config.projection_size
# and vision_config.hidden_size in the model config). A different model means a new
# migration, because pgvector columns have a fixed size.
EMBEDDING_DIM = 768

# Deterministic constraint names. Without them Postgres invents names, and a later
# Alembic migration can't reliably drop or alter a constraint it can't name.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def created_at_column() -> Mapped[datetime]:
    # The DB clock sets it, so every writer (app, scripts, psql) agrees, and
    # timezone-aware so the server's local timezone never leaks into the data.
    return mapped_column(DateTime(timezone=True), server_default=func.now())


def str_enum(enum_cls: type[enum.StrEnum], name: str) -> Enum:
    # VARCHAR + CHECK instead of a native Postgres ENUM: Alembic autogenerate
    # doesn't detect new values in native enums, while changing a CHECK is a
    # one-line migration. values_callable stores "wrong_object", not the member name.
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=max(len(m.value) for m in enum_cls),
        values_callable=lambda cls: [m.value for m in cls],
    )


class WordSource(enum.StrEnum):
    SEED = "seed"  # loaded from the hand-checked labels_ko.csv
    VLM = "vlm"  # proposed by the Gemini vision fallback for an object not in the list


class WordStatus(enum.StrEnum):
    # Only verified words are matched by the fast path and shown without a badge.
    VERIFIED = "verified"
    # Proposed by Gemini, usable right away, but shown as unverified until reviewed.
    UNVERIFIED = "unverified"
    # Kept rather than deleted, so the same junk proposal isn't inserted again.
    REJECTED = "rejected"


class HuntPlace(enum.StrEnum):
    """Where a daily hunt word is usually found."""

    HOME = "home"
    OUTSIDE = "outside"


class LlmPurpose(enum.StrEnum):
    SENTENCE = "sentence"  # the example sentence for a word
    VISION = "vision"  # the Gemini fallback naming the object in a photo (phase 3)


class PhotoRoute(enum.StrEnum):
    """How a photo's word was chosen. The fallback rate is then one GROUP BY."""

    FAST = "fast"  # SigLIP's top score cleared RECOGNITION_MIN_SCORE
    VLM = "vlm"  # the Gemini vision fallback named it
    USER = "user"  # the user picked it after "Is it one of these?"


class ReviewKind(enum.StrEnum):
    RECALL = "recall"  # "What is this?": moves the card's Leitner box
    LISTEN = "listen"  # the listening round (planned): never moves a box


class FeedbackReason(enum.StrEnum):
    WRONG_OBJECT = "wrong_object"
    WRONG_KOREAN = "wrong_korean"
    OTHER = "other"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("daily_quota >= 0", name="daily_quota_nonnegative"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # 320 = the longest valid email address (64 local + @ + 255 domain).
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # Per-user override of USER_DAILY_UPLOADS; NULL means "use the setting", so
    # changing the default is a config change, not a data migration.
    daily_quota: Mapped[int | None]
    created_at: Mapped[datetime] = created_at_column()


class Word(Base):
    """The vocabulary and card cache: one row per object label, shared by all users.

    Vocabulary fields (korean, romanization, topik_level) come from labels_ko.csv
    (source=seed) or from a reviewed Gemini proposal (source=vlm); the sentence
    generator only writes `example` and `example_en`. Those are nullable so a word
    can exist before its sentence is generated (or after a Korean-word fix voids it).
    """

    __tablename__ = "words"
    __table_args__ = (
        # TOPIK has 6 levels.
        CheckConstraint("topik_level BETWEEN 1 AND 6", name="topik_level_range"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # The UNIQUE constraint already builds the index PLAN.md asks for on label_en;
    # a separate index would duplicate it and slow down writes.
    label_en: Mapped[str] = mapped_column(String(100), unique=True)
    korean: Mapped[str] = mapped_column(String(100))
    romanization: Mapped[str] = mapped_column(String(100))
    # Nullable: a word Gemini proposes gets its level from the admin at review.
    # NULL passes the CHECK below, so seeded words still can't hold 0 or 7.
    topik_level: Mapped[int | None] = mapped_column(SmallInteger)
    example: Mapped[str | None] = mapped_column(Text)
    # English translation of `example`, hidden on the card until tapped.
    example_en: Mapped[str | None] = mapped_column(Text)
    audio_url: Mapped[str | None] = mapped_column(String(1024))
    source: Mapped[WordSource] = mapped_column(
        str_enum(WordSource, "word_source"), server_default=WordSource.SEED.value
    )
    status: Mapped[WordStatus] = mapped_column(
        str_enum(WordStatus, "word_status"), server_default=WordStatus.VERIFIED.value
    )
    # SigLIP 2 text embedding of the label's prompt, written by the embed_words job.
    # NULL until the job runs, so a word is usable for cards before it's matchable.
    # No vector index yet: an exact scan over a few thousand rows is fast enough,
    # and an approximate (HNSW) index would change results the eval measured.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    # The model id that produced `embedding`. Recognition only compares rows from
    # the current model, and changing the model makes the job re-embed everything.
    embedding_model: Mapped[str | None] = mapped_column(String(200))
    # Set by hand in labels_ko.csv for the few words the daily hunt may ask for;
    # NULL for the rest. Never documents, keys or other private things.
    hunt: Mapped[HuntPlace | None] = mapped_column(str_enum(HuntPlace, "word_hunt"))
    created_at: Mapped[datetime] = created_at_column()


class DailyHuntWord(Base):
    """One of a day's hunt words, the same for every user.

    Stored rather than drawn again on each request, so a change to the
    vocabulary can't swap the words halfway through the day.
    """

    __tablename__ = "daily_hunt_words"

    # The Seoul date (services/limits.py, DAY_ZONE).
    day: Mapped[date] = mapped_column(primary_key=True)
    word_id: Mapped[int] = mapped_column(ForeignKey("words.id"), primary_key=True)


class Photo(Base):
    """Every upload and which model path handled it (input for evaluation)."""

    __tablename__ = "photos"
    __table_args__ = (Index(None, "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # CASCADE: deleting an account deletes the user's data (needed for PIPA requests).
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    s3_key: Mapped[str] = mapped_column(String(1024), unique=True)
    # The copy that outlives the original. Only set while a card uses the photo;
    # NULL also means "not made yet", which app.sync_thumbnails fixes.
    thumb_key: Mapped[str | None] = mapped_column(String(1024), unique=True)
    # Nullable: recognition can fail, and the upload is still worth recording.
    word_id: Mapped[int | None] = mapped_column(ForeignKey("words.id"))
    # Nullable: the VLM fallback names an object without a comparable score.
    confidence: Mapped[float | None]
    # The model id (e.g. the SigLIP checkpoint or the VLM name), not just "hf"/"vlm",
    # so eval can tell model versions apart.
    model_used: Mapped[str] = mapped_column(String(200))
    latency_ms: Mapped[int]
    # NULL while no word is chosen (the picker is waiting), and for photos from
    # before this column: their path can't be told apart after the fact.
    route: Mapped[PhotoRoute | None] = mapped_column(str_enum(PhotoRoute, "photo_route"))
    created_at: Mapped[datetime] = created_at_column()

    word: Mapped["Word | None"] = relationship()


class UserCard(Base):
    """A user's copy of a word in their deck, with its Leitner state."""

    __tablename__ = "user_cards"
    __table_args__ = (
        # One card per word per user: a second photo of a cup shouldn't add a second cup card.
        UniqueConstraint("user_id", "word_id"),
        CheckConstraint("box BETWEEN 1 AND 5", name="box_range"),
        CheckConstraint("times_correct >= 0", name="times_correct_nonnegative"),
        CheckConstraint("times_wrong >= 0", name="times_wrong_nonnegative"),
        # Serves "next due card for this user" without scanning every user's cards.
        Index(None, "user_id", "next_review_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # No ondelete on words: they're shared, so deleting one must fail loudly
    # rather than silently remove cards from every user's deck.
    word_id: Mapped[int] = mapped_column(ForeignKey("words.id"))
    # SET NULL: photos are deleted after a retention period, but the card stays.
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id", ondelete="SET NULL"))
    box: Mapped[int] = mapped_column(SmallInteger, server_default="1")
    next_review_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    times_correct: Mapped[int] = mapped_column(server_default="0")
    times_wrong: Mapped[int] = mapped_column(server_default="0")
    created_at: Mapped[datetime] = created_at_column()

    word: Mapped[Word] = relationship()
    photo: Mapped[Photo | None] = relationship()


class Review(Base):
    """One row per answer. user_cards only keeps totals, and both the streak and
    "reviews per active user" need to know when."""

    __tablename__ = "reviews"
    # One user's days, for the streak on the Today screen.
    __table_args__ = (Index(None, "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # The word, not the card: removing a card must not erase past days.
    word_id: Mapped[int] = mapped_column(ForeignKey("words.id"))
    kind: Mapped[ReviewKind] = mapped_column(str_enum(ReviewKind, "review_kind"))
    correct: Mapped[bool]
    created_at: Mapped[datetime] = created_at_column()


class LlmCall(Base):
    """One row per Gemini request, failed ones included (CLAUDE.md rule 10).

    Cost per card, LLM latency and the global daily cap all come from this table,
    so those numbers are measured, not estimated.
    """

    __tablename__ = "llm_calls"
    # The global daily cap counts today's rows on every Gemini call.
    __table_args__ = (Index(None, "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # SET NULL, not CASCADE: deleting an account removes its data, but what its
    # calls cost stays part of the totals. NULL also covers calls with no user.
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    purpose: Mapped[LlmPurpose] = mapped_column(str_enum(LlmPurpose, "llm_purpose"))
    model: Mapped[str] = mapped_column(String(100))
    # NULL when the provider reported no usage, e.g. the request failed.
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    latency_ms: Mapped[int]
    # The request itself succeeded. A reply that then failed validation is still
    # ok: it was delivered and billed, and the retry shows up as its own row.
    ok: Mapped[bool]
    created_at: Mapped[datetime] = created_at_column()


class Feedback(Base):
    """'This is wrong' reports: the corrections dataset for evaluation."""

    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # SET NULL for the same retention reason as user_cards.photo_id.
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id", ondelete="SET NULL"))
    word_id: Mapped[int | None] = mapped_column(ForeignKey("words.id"))
    reason: Mapped[FeedbackReason] = mapped_column(str_enum(FeedbackReason, "feedback_reason"))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
