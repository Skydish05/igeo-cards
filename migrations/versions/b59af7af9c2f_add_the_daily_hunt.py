"""add the daily hunt

Revision ID: b59af7af9c2f
Revises: e3320bd0b7e9
Create Date: 2027-01-02 17:45:17.501607

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b59af7af9c2f"
down_revision: str | Sequence[str] | None = "e3320bd0b7e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable, and filled by app.seed_words from labels_ko.csv right after this
    # migration. VARCHAR + a named CHECK, like the other enums (models.py).
    op.add_column("words", sa.Column("hunt", sa.String(length=7), nullable=True))
    op.create_check_constraint(op.f("ck_words_word_hunt"), "words", "hunt IN ('home', 'outside')")
    op.create_table(
        "daily_hunt_words",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("word_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["word_id"], ["words.id"], name=op.f("fk_daily_hunt_words_word_id_words")
        ),
        sa.PrimaryKeyConstraint("day", "word_id", name=op.f("pk_daily_hunt_words")),
    )


def downgrade() -> None:
    op.drop_table("daily_hunt_words")
    op.drop_constraint(op.f("ck_words_word_hunt"), "words", type_="check")
    op.drop_column("words", "hunt")
