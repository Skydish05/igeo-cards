"""Example sentences, generated once per word and shared by every user.

The card appears as soon as its word is known; the page then asks
GET /words/{id}/sentence for the sentence. So the slowest LLM call is never
part of the photo request (docs/PLAN.md, recognition pipeline, step 8).
"""

import logging
from collections.abc import Callable

import anyio.from_thread
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import LlmPurpose, Word, WordStatus
from app.services.card_generator import (
    CardGenerationError,
    LLMClient,
    LLMError,
    VocabEntry,
    generate_card,
)
from app.services.llm_calls import RecordingClient, save_calls

logger = logging.getLogger(__name__)

# pg_advisory_xact_lock(key1, key2): key1 says which kind of lock this is, so a
# later advisory lock on some other table's ids can't collide with word 42's.
SENTENCE_LOCK = 1


def has_sentence(word: Word) -> bool:
    # A sentence from before translations existed counts as missing: it is
    # regenerated once, with its translation.
    return word.example is not None and word.example_en is not None


def ensure_sentence(
    db: Session,
    word_id: int,
    llm: LLMClient,
    *,
    user_id: int,
    llm_available: Callable[[], bool],
) -> Word | None:
    """Return the word, writing its sentence first if it has none and Gemini is
    available. None for a missing or rejected word.

    The returned word may still have no sentence: Gemini is off, today's cap is
    used up, or the call failed. The page then says "coming later", and the
    next load tries again. A failure here never fails the card.

    Must run in a worker thread (a sync route): the LLM call goes back to the
    event loop with anyio.from_thread.run, as in the photo route.
    """
    word = db.get(Word, word_id)
    if word is None or word.status == WordStatus.REJECTED:
        return None
    if has_sentence(word) or not llm_available():
        return word

    # One Gemini call per word, however many users open it at once: the lock
    # makes them queue, and each re-reads the word once it has the lock. The
    # second one finds the first one's sentence and returns it.
    # The cost: the lock lives in this transaction, so one pooled connection
    # stays busy for the length of the call. Fine at tester scale; a queue
    # would be the next step (docs/ARCHITECTURE.md, section 9).
    db.execute(select(func.pg_advisory_xact_lock(SENTENCE_LOCK, word_id)))
    db.refresh(word)
    if has_sentence(word):
        db.commit()
        return word

    entry = VocabEntry(word.label_en, word.korean, word.romanization, word.topik_level)
    recorder = RecordingClient(llm)
    try:
        card = anyio.from_thread.run(generate_card, entry, recorder)
    except (CardGenerationError, LLMError) as exc:
        logger.warning("sentence for word %s not written: %s", word_id, exc)
        card = None
    # Every attempt was a billed request, and the daily cap counts them.
    save_calls(db, recorder.calls, LlmPurpose.SENTENCE, user_id)
    if card is not None:
        # Only the sentence fields (rule 1), and only if the Korean is still the
        # one the sentence was written for: an admin edit during the call wins.
        db.execute(
            update(Word)
            .where(Word.id == word_id, Word.korean == entry.korean)
            .values(example=card.example, example_en=card.example_en)
        )
    db.commit()  # also releases the lock
    db.refresh(word)
    return word
