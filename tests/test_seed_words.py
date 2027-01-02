from collections import Counter
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import EMBEDDING_DIM, HuntPlace, User, UserCard, Word, WordSource, WordStatus
from app.seed_words import SyncResult, sync_seed_words
from app.services.cache import load_vocabulary, normalize_label
from app.services.card_generator import VocabEntry
from app.services.hunt import REST_DAYS, WORDS_PER_DAY

CUP = VocabEntry(label_en="cup", korean="컵", romanization="keop", topik_level=1)
BOTTLE = VocabEntry(label_en="bottle", korean="병", romanization="byeong", topik_level=2)


def vocab(*entries: VocabEntry) -> dict[str, VocabEntry]:
    return {normalize_label(entry.label_en): entry for entry in entries}


def word(db: Session, label: str) -> Word:
    return db.scalars(select(Word).where(Word.label_en == label)).one()


def test_adds_every_csv_word_as_a_verified_seed_word(db_session: Session):
    result = sync_seed_words(db_session, vocab(CUP, BOTTLE))

    assert result == SyncResult(added=2)
    cup = word(db_session, "cup")
    assert (cup.korean, cup.romanization, cup.topik_level) == ("컵", "keop", 1)
    assert (cup.source, cup.status, cup.example) == (WordSource.SEED, WordStatus.VERIFIED, None)


def test_second_run_changes_nothing_and_keeps_the_sentence(db_session: Session):
    sync_seed_words(db_session, vocab(CUP))
    word(db_session, "cup").example = "컵이 있어요."
    db_session.commit()

    result = sync_seed_words(db_session, vocab(CUP))

    assert result == SyncResult()
    assert word(db_session, "cup").example == "컵이 있어요."


def test_changed_korean_updates_the_word_and_clears_its_sentence(db_session: Session):
    sync_seed_words(db_session, vocab(CUP))
    cup = word(db_session, "cup")
    cup.example, cup.example_en = "컵이 있어요.", "There is a cup."
    db_session.commit()
    fixed = VocabEntry(label_en="cup", korean="잔", romanization="jan", topik_level=2)

    result = sync_seed_words(db_session, vocab(fixed))

    assert result == SyncResult(updated=1)
    cup = word(db_session, "cup")
    assert (cup.korean, cup.romanization, cup.topik_level) == ("잔", "jan", 2)
    assert (cup.example, cup.example_en) == (None, None)


def test_word_removed_from_the_csv_is_rejected_but_kept_for_existing_cards(db_session: Session):
    sync_seed_words(db_session, vocab(CUP, BOTTLE))
    user = User(email="learner@example.com", password_hash="not-a-real-hash")
    db_session.add(user)
    db_session.flush()
    db_session.add(UserCard(user_id=user.id, word_id=word(db_session, "bottle").id))
    db_session.commit()

    result = sync_seed_words(db_session, vocab(CUP))

    assert result == SyncResult(retired=1)
    assert word(db_session, "bottle").status is WordStatus.REJECTED
    # Running again doesn't count it a second time.
    assert sync_seed_words(db_session, vocab(CUP)) == SyncResult()


def test_gemini_words_not_in_the_csv_are_left_alone(db_session: Session):
    db_session.add(
        Word(
            label_en="air fryer",
            korean="에어프라이어",
            romanization="eeopeuraieo",
            source=WordSource.VLM,
            status=WordStatus.UNVERIFIED,
        )
    )
    db_session.commit()

    result = sync_seed_words(db_session, vocab(CUP))

    assert result == SyncResult(added=1)
    fryer = word(db_session, "air fryer")
    assert (fryer.source, fryer.status) == (WordSource.VLM, WordStatus.UNVERIFIED)


def test_gemini_word_added_to_the_csv_becomes_a_verified_seed_word(db_session: Session):
    db_session.add(
        Word(
            label_en="cup",
            korean="컵",
            romanization="keop",
            topik_level=1,
            source=WordSource.VLM,
            status=WordStatus.UNVERIFIED,
            example="컵이 있어요.",
        )
    )
    db_session.commit()

    result = sync_seed_words(db_session, vocab(CUP))

    assert result == SyncResult(updated=1)
    cup = word(db_session, "cup")
    assert (cup.source, cup.status) == (WordSource.SEED, WordStatus.VERIFIED)
    # Same vocabulary fields, so the sentence written for them is still right.
    assert cup.example == "컵이 있어요."


def test_bundled_csv_loads_every_word(db_session: Session):
    bundled = load_vocabulary(get_settings().vocab_path)

    result = sync_seed_words(db_session, bundled)

    assert result == SyncResult(added=len(bundled))
    verified = db_session.scalars(select(Word).where(Word.status == WordStatus.VERIFIED)).all()
    assert len(verified) == len(bundled)


def test_new_spelling_renames_the_word_and_drops_its_embedding(db_session: Session):
    # The embedding prompt uses the spelling, so the old vector no longer matches.
    db_session.add(
        Word(
            label_en="id card",
            korean="신분증",
            romanization="sinbunjeung",
            topik_level=2,
            example="신분증을 보여 주세요.",
            embedding=[1.0] + [0.0] * (EMBEDDING_DIM - 1),
            embedding_model="test/siglip",
        )
    )
    db_session.commit()
    id_card = VocabEntry(
        label_en="ID card", korean="신분증", romanization="sinbunjeung", topik_level=2
    )

    result = sync_seed_words(db_session, vocab(id_card))

    assert result == SyncResult(updated=1)
    renamed = word(db_session, "ID card")
    assert (renamed.embedding, renamed.embedding_model) == (None, None)
    # Same Korean word, so its sentence stays.
    assert renamed.example == "신분증을 보여 주세요."
    assert sync_seed_words(db_session, vocab(id_card)) == SyncResult()


def test_a_changed_hunt_mark_keeps_the_sentence(db_session: Session):
    sync_seed_words(db_session, vocab(CUP))
    word(db_session, "cup").example = "컵이 있어요."
    db_session.commit()

    marked = sync_seed_words(db_session, vocab(replace(CUP, hunt=HuntPlace.HOME)))

    assert marked == SyncResult(updated=1)
    assert word(db_session, "cup").hunt is HuntPlace.HOME
    assert word(db_session, "cup").example == "컵이 있어요."
    assert sync_seed_words(db_session, vocab(CUP)) == SyncResult(updated=1)
    assert word(db_session, "cup").hunt is None


def test_the_hunt_never_asks_for_something_private():
    vocabulary = load_vocabulary(get_settings().vocab_path).values()
    marked = {entry.label_en for entry in vocabulary if entry.hunt}

    # A list of what must stay out, so a later edit of the CSV can't add it by
    # mistake. A key can be copied from a photo; a mirror shows a person.
    private = (
        "ID card|passport|credit card|transportation card|banknote|receipt|ticket|wallet|key|"
        "medicine|envelope|mailbox|digital door lock|doorbell|mirror|window|bed|toilet|bathtub|"
        "smartphone|laptop|computer|monitor|tablet|car|taxi|bus|motorcycle|truck"
    ).split("|")
    assert marked.isdisjoint(private)
    assert set(private) <= {entry.label_en for entry in vocabulary}  # no typo above


def test_enough_hunt_words_for_a_week_without_repeats():
    places = Counter(entry.hunt for entry in load_vocabulary(get_settings().vocab_path).values())

    for place, per_day in WORDS_PER_DAY.items():
        assert places[place] >= per_day * (REST_DAYS + 1)
