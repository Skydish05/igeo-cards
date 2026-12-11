"""add photos.route (fast / vlm / user)

Revision ID: 371bf5b5c37c
Revises: 636839858e55
Create Date: 2026-12-11 10:34:31.228511

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "371bf5b5c37c"
down_revision: str | Sequence[str] | None = "636839858e55"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable with no backfill: for existing photos with a word, a fast-path
    # match and a user's pick look the same, so guessing would skew the
    # fallback-rate query. VARCHAR + a named CHECK, like the other enums (models.py).
    op.add_column("photos", sa.Column("route", sa.String(length=4), nullable=True))
    op.create_check_constraint(
        op.f("ck_photos_photo_route"), "photos", "route IN ('fast', 'vlm', 'user')"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_photos_photo_route"), "photos", type_="check")
    op.drop_column("photos", "route")
