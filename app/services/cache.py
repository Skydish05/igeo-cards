"""The words cache: one generated card per object label, shared by every user."""

import csv
from collections.abc import Callable
from pathlib import Path

import anyio.from_thread
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import LlmPurpose, Word, WordSource, WordStatus
from app.services.card_generator import LLMClient, VocabEntry, generate_card
from app.services.llm_calls import RecordingClient, save_calls

Vocabulary = dict[str, VocabEntry]


class UnknownLabelError(Exception):
    """The model returned a label the CSV doesn't have (the two copies drifted). Maps to 502."""


def normalize_label(label: str) -> str:
    # Lowercase and collapse whitespace so "ID card", "id card" and "id  card " all
    # find the same word. A lookup key only; words keep the CSV's spelling.
    return " ".join(label.lower().split())


def load_vocabulary(path: Path) -> Vocabulary:
    vocab: Vocabulary = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            # The CSV's spelling is what's stored, shown, and embedded: SigLIP's
            # tokenizer is case-sensitive, so "ID card" and "id card" are different
            # prompts. The normalized form is only the lookup key.
            label_en = " ".join(row["label_en"].split())
            # Checked here since the model service no longer reads the CSV: a
            # blank label would become a word nobody can photograph.
            if not label_en:
                raise ValueError(f"{path}: blank label_en")
            key = normalize_label(label_en)
            # Two rows that normalize the same would make the lookup ambiguous.
            if key in vocab:
                raise ValueError(f"{path}: duplicate label after normalizing: {key!r}")
            vocab[key] = VocabEntry(
                label_en=label_en,
                korean=row["korean"].strip(),
                romanization=row["romanization"].strip(),
                topik_level=int(row["topik_level"]),
            )
    return vocab


def _is_current(word: Word, entry: VocabEntry) -> bool:
    # A cached row only counts if its vocabulary still matches the CSV: after a CSV
    # fix (say 학생증 -> 신분증), the old example sentence uses the wrong word.
    return word.example is not None and (word.korean, word.romanization, word.topik_level) == (
        entry.korean,
        entry.romanization,
        entry.topik_level,
    )


def get_or_create_word(
    db: Session,
    vocab: Vocabulary,
    label_en: str,
    llm: LLMClient,
    *,
    user_id: int | None,
    llm_available: Callable[[], bool],
) -> Word:
    """Return the cached word for a label, generating its example sentence on a miss.

    Every LLM call made for it is saved to llm_calls under `user_id`.
    `llm_available` is asked only on a miss, so cached cards cost no extra query.
    When it says no (Gemini switched off, or the daily cap reached), the word is
    returned without a sentence; the next miss with Gemini available writes it.

    Must run in a worker thread (a sync FastAPI route): the async LLM call is sent
    back to the event loop with anyio.from_thread.run.
    Raises UnknownLabelError, CardGenerationError, or LLMError.
    """
    entry = vocab.get(normalize_label(label_en))
    if entry is None:
        raise UnknownLabelError(label_en)

    word = db.scalar(select(Word).where(Word.label_en == entry.label_en))
    if word is not None and _is_current(word, entry):
        return word

    if not llm_available():
        # Still a card, just without a sentence ("coming later" on the page):
        # recognition and the vocabulary don't depend on Gemini. A stale sentence
        # is cleared rather than kept, since it was written for another word.
        word = _upsert_word(db, entry, example=None)
        db.commit()
        return word

    # End the read transaction before the slow LLM call, so this request doesn't
    # hold a pooled connection (idle in transaction) for seconds while it waits.
    # commit, not rollback: nothing is pending, and rollback would also expire the
    # objects already loaded (like the current user), costing reload queries.
    db.commit()
    recorder = RecordingClient(llm)
    try:
        card = anyio.from_thread.run(generate_card, entry, recorder)
    finally:
        # Saved even when generation fails: every attempt was a billed request,
        # and the global daily cap must count them too.
        save_calls(db, recorder.calls, LlmPurpose.SENTENCE, user_id)
        db.commit()

    word = _upsert_word(db, entry, example=card.example)
    # Committed now, apart from the photo and card: the LLM call is already paid
    # for, and the cached word stays useful even if a later step fails.
    db.commit()
    return word


def _upsert_word(db: Session, entry: VocabEntry, example: str | None) -> Word:
    # Vocabulary fields come from the CSV entry, never from the LLM (rule 1).
    values = {
        "korean": entry.korean,
        "romanization": entry.romanization,
        "topik_level": entry.topik_level,
        "example": example,
        "source": WordSource.SEED,
    }
    # An upsert instead of a plain INSERT: two users photographing a new object at
    # once both generate, and the second write must update, not crash on the
    # unique label. Either sentence is valid, so last write wins.
    stmt = (
        insert(Word)
        .values(label_en=entry.label_en, **values)
        .on_conflict_do_update(index_elements=[Word.label_en], set_=values)
        .returning(Word)
    )
    # populate_existing refreshes a stale Word already loaded in this session.
    return db.scalars(stmt, execution_options={"populate_existing": True}).one()


def find_or_create_proposed_word(
    db: Session, label_en: str, korean: str, romanization: str
) -> Word | None:
    """The word for a Gemini "new object" answer: an existing row with that label
    (any status, so two users photographing the same new thing share one row),
    or a new unverified one. None when the label was rejected at review.

    Never changes an existing row (rule 1): a proposal for a known label just
    uses that word, whatever Korean Gemini suggested this time.
    """
    key = normalize_label(label_en)
    # lower() on both sides: seed labels keep the CSV's spelling ("ID card").
    by_label = select(Word).where(func.lower(Word.label_en) == key)
    word = db.scalar(by_label)
    if word is None:
        # DO NOTHING, then read: when two requests insert the same new label at
        # once, the second one's insert is skipped and it reads the first's row.
        db.execute(
            insert(Word)
            .values(
                label_en=key,
                korean=korean,
                romanization=romanization,
                topik_level=None,  # set by the admin at review
                source=WordSource.VLM,
                status=WordStatus.UNVERIFIED,
            )
            .on_conflict_do_nothing(index_elements=[Word.label_en])
        )
        word = db.scalars(by_label).one()
    return None if word.status == WordStatus.REJECTED else word
