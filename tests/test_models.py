import math

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session

from app.models import (
    EMBEDDING_DIM,
    Feedback,
    FeedbackReason,
    LlmCall,
    LlmPurpose,
    Photo,
    User,
    UserCard,
    Word,
    WordSource,
    WordStatus,
)


def make_user(session: Session, email: str = "learner@example.com") -> User:
    user = User(email=email, password_hash="not-a-real-hash")
    session.add(user)
    session.flush()
    return user


def make_word(session: Session, label_en: str = "cup", **overrides) -> Word:
    fields = {"korean": "컵", "romanization": "keop", "topik_level": 1} | overrides
    word = Word(label_en=label_en, **fields)
    session.add(word)
    session.flush()
    return word


def make_photo(session: Session, user: User, word: Word) -> Photo:
    photo = Photo(
        user_id=user.id,
        s3_key=f"photos/{user.id}/{word.label_en}.jpg",
        word_id=word.id,
        confidence=0.9,
        model_used="test-model",
        latency_ms=120,
    )
    session.add(photo)
    session.flush()
    return photo


def count(session: Session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


def test_new_user_gets_database_defaults(db_session: Session):
    user = make_user(db_session)
    db_session.refresh(user)

    # No override: the user gets USER_DAILY_UPLOADS.
    assert user.daily_quota is None
    assert user.created_at.tzinfo is not None


def test_new_card_starts_in_box_1_and_is_due(db_session: Session):
    user, word = make_user(db_session), make_word(db_session)
    card = UserCard(user_id=user.id, word_id=word.id)
    db_session.add(card)
    db_session.flush()
    db_session.refresh(card)

    assert (card.box, card.times_correct, card.times_wrong) == (1, 0, 0)
    assert card.next_review_at <= db_session.scalar(select(func.now()))


def test_word_defaults_to_a_verified_seed_word_without_sentence_or_embedding(
    db_session: Session,
):
    word = make_word(db_session)
    db_session.refresh(word)

    assert word.source is WordSource.SEED
    assert word.status is WordStatus.VERIFIED
    assert (word.example, word.example_en) == (None, None)
    assert (word.embedding, word.embedding_model) == (None, None)


def test_word_without_topik_level_is_allowed(db_session: Session):
    # A Gemini-proposed word gets its level at review.
    word = make_word(db_session, topik_level=None, source=WordSource.VLM)
    db_session.refresh(word)

    assert word.topik_level is None


def embedding(*weights: float) -> list[float]:
    """A unit vector with the given leading components and zeros after them."""
    vector = list(weights) + [0.0] * (EMBEDDING_DIM - len(weights))
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector]


def test_embedding_round_trips(db_session: Session):
    vector = embedding(0.6, 0.8)
    word = make_word(db_session, embedding=vector, embedding_model="test-model")
    db_session.expire(word)

    assert list(word.embedding) == pytest.approx(vector)
    assert word.embedding_model == "test-model"


def test_nearest_words_come_back_in_cosine_distance_order(db_session: Session):
    # The recognition query in miniature: closest embedding first.
    make_word(db_session, "bottle", korean="병", romanization="byeong", embedding=embedding(0, 1))
    make_word(db_session, "cup", embedding=embedding(1, 0))
    make_word(db_session, "mug", korean="머그", romanization="meogeu", embedding=embedding(1, 0.5))
    query = embedding(1, 0.1)

    nearest = db_session.scalars(
        select(Word.label_en).order_by(Word.embedding.cosine_distance(query)).limit(2)
    ).all()

    assert nearest == ["cup", "mug"]


def test_embedding_of_the_wrong_size_is_rejected(db_session: Session):
    # Vectors from two models must never mix in one column.
    with pytest.raises(StatementError, match=f"expected {EMBEDDING_DIM} dimensions"):
        make_word(db_session, embedding=[1.0, 0.0, 0.0])


def test_enum_columns_store_the_value_not_the_member_name(db_session: Session):
    user = make_user(db_session)
    db_session.add(Feedback(user_id=user.id, reason=FeedbackReason.WRONG_KOREAN))
    db_session.flush()

    stored = db_session.scalar(text("SELECT reason FROM feedback"))

    assert stored == "wrong_korean"


def test_duplicate_email_is_rejected(db_session: Session):
    make_user(db_session)

    with pytest.raises(IntegrityError, match="uq_users_email"):
        make_user(db_session)


def test_duplicate_label_is_rejected(db_session: Session):
    make_word(db_session)

    with pytest.raises(IntegrityError, match="uq_words_label_en"):
        make_word(db_session)


def test_second_card_for_the_same_word_is_rejected(db_session: Session):
    user, word = make_user(db_session), make_word(db_session)
    db_session.add(UserCard(user_id=user.id, word_id=word.id))
    db_session.flush()

    db_session.add(UserCard(user_id=user.id, word_id=word.id))
    with pytest.raises(IntegrityError, match="uq_user_cards_user_id_word_id"):
        db_session.flush()


@pytest.mark.parametrize("box", [0, 6])
def test_box_outside_1_to_5_is_rejected(db_session: Session, box: int):
    user, word = make_user(db_session), make_word(db_session)

    db_session.add(UserCard(user_id=user.id, word_id=word.id, box=box))
    with pytest.raises(IntegrityError, match="ck_user_cards_box_range"):
        db_session.flush()


def test_negative_answer_count_is_rejected(db_session: Session):
    user, word = make_user(db_session), make_word(db_session)

    db_session.add(UserCard(user_id=user.id, word_id=word.id, times_wrong=-1))
    with pytest.raises(IntegrityError, match="ck_user_cards_times_wrong_nonnegative"):
        db_session.flush()


@pytest.mark.parametrize("level", [0, 7])
def test_topik_level_outside_1_to_6_is_rejected(db_session: Session, level: int):
    with pytest.raises(IntegrityError, match="ck_words_topik_level_range"):
        make_word(db_session, topik_level=level)


# Raw SQL on purpose: the ORM refuses unknown enum values before they reach the
# database, but the CHECK must also stop scripts and psql sessions.
def test_unknown_feedback_reason_is_rejected_by_the_database(db_session: Session):
    user = make_user(db_session)

    with pytest.raises(IntegrityError, match="ck_feedback_feedback_reason"):
        db_session.execute(
            text("INSERT INTO feedback (user_id, reason) VALUES (:user_id, 'bogus')"),
            {"user_id": user.id},
        )


# "hf" was the old name for "seed"; the migration renamed it, so it's invalid now.
@pytest.mark.parametrize("source", ["gpt", "hf"])
def test_unknown_word_source_is_rejected_by_the_database(db_session: Session, source: str):
    with pytest.raises(IntegrityError, match="ck_words_word_source"):
        db_session.execute(
            text(
                "INSERT INTO words (label_en, korean, romanization, topik_level, source) "
                "VALUES ('cup', '컵', 'keop', 1, :source)"
            ),
            {"source": source},
        )


def test_unknown_word_status_is_rejected_by_the_database(db_session: Session):
    with pytest.raises(IntegrityError, match="ck_words_word_status"):
        db_session.execute(
            text(
                "INSERT INTO words (label_en, korean, romanization, status) "
                "VALUES ('cup', '컵', 'keop', 'pending')"
            )
        )


def test_deleting_a_user_deletes_their_photos_cards_and_feedback(db_session: Session):
    user, word = make_user(db_session), make_word(db_session)
    photo = make_photo(db_session, user, word)
    db_session.add_all(
        [
            UserCard(user_id=user.id, word_id=word.id, photo_id=photo.id),
            Feedback(user_id=user.id, photo_id=photo.id, reason=FeedbackReason.OTHER),
        ]
    )
    db_session.flush()

    db_session.execute(delete(User).where(User.id == user.id))

    assert [count(db_session, m) for m in (Photo, UserCard, Feedback)] == [0, 0, 0]
    # Words are shared across users, so they survive.
    assert count(db_session, Word) == 1


def test_deleting_a_photo_keeps_the_card_and_feedback(db_session: Session):
    user, word = make_user(db_session), make_word(db_session)
    photo = make_photo(db_session, user, word)
    card = UserCard(user_id=user.id, word_id=word.id, photo_id=photo.id)
    feedback = Feedback(user_id=user.id, photo_id=photo.id, reason=FeedbackReason.WRONG_OBJECT)
    db_session.add_all([card, feedback])
    db_session.flush()

    db_session.execute(delete(Photo).where(Photo.id == photo.id))
    db_session.refresh(card)
    db_session.refresh(feedback)

    assert card.photo_id is None
    assert feedback.photo_id is None


def test_deleting_a_word_in_someones_deck_is_refused(db_session: Session):
    user, word = make_user(db_session), make_word(db_session)
    db_session.add(UserCard(user_id=user.id, word_id=word.id))
    db_session.flush()

    with pytest.raises(IntegrityError, match="fk_user_cards_word_id_words"):
        db_session.execute(delete(Word).where(Word.id == word.id))


def make_llm_call(session: Session, user: User | None, **overrides) -> LlmCall:
    fields = {
        "purpose": LlmPurpose.SENTENCE,
        "model": "gemini-test",
        "input_tokens": 200,
        "output_tokens": 20,
        "latency_ms": 800,
        "ok": True,
    } | overrides
    call = LlmCall(user_id=user.id if user else None, **fields)
    session.add(call)
    session.flush()
    return call


def test_llm_call_survives_its_user_being_deleted(db_session: Session):
    # The account's data goes, but what its calls cost stays in the totals.
    user = make_user(db_session)
    call = make_llm_call(db_session, user)

    db_session.execute(delete(User).where(User.id == user.id))
    db_session.refresh(call)

    assert call.user_id is None
    assert call.created_at is not None


def test_unknown_llm_purpose_is_rejected_by_the_database(db_session: Session):
    with pytest.raises(IntegrityError, match="ck_llm_calls_llm_purpose"):
        db_session.execute(
            text(
                "INSERT INTO llm_calls (purpose, model, latency_ms, ok) "
                "VALUES ('poetry', 'gemini-test', 1, true)"
            )
        )


def test_negative_daily_quota_is_rejected_by_the_database(db_session: Session):
    with pytest.raises(IntegrityError, match="ck_users_daily_quota_nonnegative"):
        make_user(db_session).daily_quota = -1
        db_session.flush()
