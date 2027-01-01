"""add photos.thumb_key

Revision ID: e3320bd0b7e9
Revises: 371bf5b5c37c
Create Date: 2027-01-01 22:28:34.110417

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e3320bd0b7e9"
down_revision: str | Sequence[str] | None = "371bf5b5c37c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable with no backfill here: the copies are files in S3, which a migration
    # can't make. app.sync_thumbnails fills the column after the deploy's migration.
    # Nullable also keeps the previous release working, so a rollback stays safe.
    op.add_column("photos", sa.Column("thumb_key", sa.String(length=1024), nullable=True))
    op.create_unique_constraint(op.f("uq_photos_thumb_key"), "photos", ["thumb_key"])


def downgrade() -> None:
    op.drop_constraint(op.f("uq_photos_thumb_key"), "photos", type_="unique")
    op.drop_column("photos", "thumb_key")
