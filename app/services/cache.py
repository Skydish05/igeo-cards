"""The vocabulary: reading labels_ko.csv (for the seed sync) and finding or
creating the word for a Gemini proposal. Sentences are in sentences.py."""

import csv
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import HuntPlace, Word, WordSource, WordStatus
from app.services.card_generator import VocabEntry

Vocabulary = dict[str, VocabEntry]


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
                # Empty for most words. A typo raises, like a bad TOPIK level.
                hunt=HuntPlace(row["hunt"]) if row.get("hunt") else None,
            )
    return vocab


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
