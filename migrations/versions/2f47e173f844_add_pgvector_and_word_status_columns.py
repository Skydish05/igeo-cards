"""add pgvector and word status columns

Phase 1 of the pgvector redesign (docs/PLAN.md): the words table gets the SigLIP 2
embedding and the model that made it, a review status for words Gemini proposes,
the English translation of the example sentence, and an optional TOPIK level.
The 'hf' source is renamed 'seed' (the row came from labels_ko.csv).

Hand-written: autogenerate doesn't emit CREATE EXTENSION, CHECK constraint
changes, or the data update.

Revision ID: 2f47e173f844
Revises: 6fa27512c2d6
Create Date: 2026-12-09 22:42:37.653430

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

# revision identifiers, used by Alembic.
revision: str = "2f47e173f844"
down_revision: str | Sequence[str] | None = "6fa27512c2d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen here instead of imported from app.models: a migration must keep doing
# what it did when it was written, even after the model changes again.
EMBEDDING_DIM = 768


def upgrade() -> None:
    # Needs a role that may create extensions: the compose Postgres user is a
    # superuser, and on RDS rds_superuser can create `vector`.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.add_column("words", sa.Column("example_en", sa.Text(), nullable=True))
    op.add_column("words", sa.Column("embedding", Vector(EMBEDDING_DIM), nullable=True))
    op.add_column("words", sa.Column("embedding_model", sa.String(length=200), nullable=True))

    # Existing rows all came from labels_ko.csv, so the default marks them verified.
    op.add_column(
        "words",
        sa.Column("status", sa.String(length=10), server_default="verified", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_words_word_status"), "words", "status IN ('verified', 'unverified', 'rejected')"
    )

    op.alter_column("words", "topik_level", existing_type=sa.SmallInteger(), nullable=True)

    # source 'hf' -> 'seed'. The old CHECK only allows 'hf'/'vlm', so it goes first,
    # and the column widens from VARCHAR(3) to fit 'seed'.
    op.drop_constraint(op.f("ck_words_word_source"), "words", type_="check")
    op.alter_column(
        "words",
        "source",
        existing_type=sa.String(length=3),
        type_=sa.String(length=4),
        server_default="seed",
        existing_nullable=False,
    )
    op.execute("UPDATE words SET source = 'seed' WHERE source = 'hf'")
    op.create_check_constraint(op.f("ck_words_word_source"), "words", "source IN ('seed', 'vlm')")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_words_word_source"), "words", type_="check")
    op.execute("UPDATE words SET source = 'hf' WHERE source = 'seed'")
    op.alter_column(
        "words",
        "source",
        existing_type=sa.String(length=4),
        type_=sa.String(length=3),
        server_default="hf",
        existing_nullable=False,
    )
    op.create_check_constraint(op.f("ck_words_word_source"), "words", "source IN ('hf', 'vlm')")

    # Fails on purpose if a word has no level (a reviewed Gemini word): inventing
    # one would put a wrong level on a card.
    op.alter_column("words", "topik_level", existing_type=sa.SmallInteger(), nullable=False)

    op.drop_constraint(op.f("ck_words_word_status"), "words", type_="check")
    op.drop_column("words", "status")
    op.drop_column("words", "embedding_model")
    op.drop_column("words", "embedding")
    op.drop_column("words", "example_en")
    op.execute("DROP EXTENSION IF EXISTS vector")
