"""Sync labels_ko.csv into the words table.

    python -m app.seed_words

Runs on every API start, right after migrations (see the Dockerfile), so the
database always holds the current hand-checked vocabulary. The embed_words job
then gives each verified word the vector that recognition searches.

A sync command instead of a data migration: migrations must never change once
written, but the CSV keeps changing (fixes, new words).
"""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_sessionmaker
from app.models import Word, WordSource, WordStatus
from app.services.cache import Vocabulary, load_vocabulary, normalize_label

# Any fixed number works; it only has to be the same for every process. It makes
# two API replicas starting at once take turns instead of racing on the inserts.
SEED_LOCK_ID = 7_401_001


@dataclass(frozen=True)
class SyncResult:
    added: int = 0
    updated: int = 0
    retired: int = 0


def sync_seed_words(db: Session, vocab: Vocabulary) -> SyncResult:
    """Make the words table match the CSV, then commit.

    - A CSV word missing from the table is added as a verified seed word.
    - A word whose Korean, romanization or TOPIK level changed is updated, and its
      example sentence is cleared: all three are inputs to the sentence prompt, so
      the old sentence was written for a different word.
    - The daily hunt mark is copied as it is.
    - Words are matched ignoring case and spacing. A word whose English spelling
      changed ("id card" -> "ID card") takes the new spelling and loses its
      embedding, because the embedding prompt uses the spelling; embed_words
      redoes it.
    - A word Gemini proposed (or a rejected one) that is now in the CSV becomes a
      verified seed word: the CSV is the reviewed list.
    - A seed word no longer in the CSV is marked rejected, not deleted: users'
      cards still point at it, but recognition stops suggesting it.
    - Gemini-proposed words that aren't in the CSV are left alone.
    """
    db.execute(select(func.pg_advisory_xact_lock(SEED_LOCK_ID)))
    existing = {normalize_label(word.label_en): word for word in db.scalars(select(Word))}
    added = updated = retired = 0

    for key, entry in vocab.items():
        word = existing.get(key)
        if word is None:
            db.add(
                Word(
                    label_en=entry.label_en,
                    korean=entry.korean,
                    romanization=entry.romanization,
                    topik_level=entry.topik_level,
                    hunt=entry.hunt,
                    source=WordSource.SEED,
                    status=WordStatus.VERIFIED,
                )
            )
            added += 1
            continue

        changed = False
        if word.label_en != entry.label_en:
            word.label_en = entry.label_en
            word.embedding = word.embedding_model = None
            changed = True
        vocab_fields = (entry.korean, entry.romanization, entry.topik_level)
        if (word.korean, word.romanization, word.topik_level) != vocab_fields:
            word.korean, word.romanization, word.topik_level = vocab_fields
            word.example = word.example_en = None
            changed = True
        if word.hunt != entry.hunt:  # not part of the sentence prompt: keep the sentence
            word.hunt = entry.hunt
            changed = True
        if (word.source, word.status) != (WordSource.SEED, WordStatus.VERIFIED):
            word.source, word.status = WordSource.SEED, WordStatus.VERIFIED
            changed = True
        updated += changed

    for key, word in existing.items():
        if (
            key not in vocab
            and word.source is WordSource.SEED
            and word.status is not WordStatus.REJECTED
        ):
            word.status = WordStatus.REJECTED
            retired += 1

    db.commit()
    return SyncResult(added=added, updated=updated, retired=retired)


def main() -> None:
    vocab = load_vocabulary(get_settings().vocab_path)
    with get_sessionmaker()() as db:
        result = sync_seed_words(db, vocab)
    print(
        f"seed_words: {len(vocab)} words in the CSV; added {result.added}, "
        f"updated {result.updated}, retired {result.retired}"
    )


if __name__ == "__main__":
    main()
