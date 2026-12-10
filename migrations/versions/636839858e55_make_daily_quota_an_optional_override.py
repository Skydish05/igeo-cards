"""make daily_quota an optional override

users.daily_quota held a placeholder default of 20 on every row. It becomes a
per-user override of USER_DAILY_UPLOADS (NULL = use the setting), so changing
the default is a config change. Hand-written: autogenerate doesn't emit the
data update or CHECK constraints.

Revision ID: 636839858e55
Revises: 42956d02e743
Create Date: 2026-12-10 14:32:29.702367

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "636839858e55"
down_revision: str | Sequence[str] | None = "42956d02e743"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "users",
        "daily_quota",
        existing_type=sa.Integer(),
        nullable=True,
        server_default=None,
    )
    # Every existing value is the old placeholder, not a deliberate override.
    op.execute("UPDATE users SET daily_quota = NULL")
    op.create_check_constraint(
        op.f("ck_users_daily_quota_nonnegative"), "users", "daily_quota >= 0"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_users_daily_quota_nonnegative"), "users", type_="check")
    op.execute("UPDATE users SET daily_quota = 20 WHERE daily_quota IS NULL")
    op.alter_column(
        "users",
        "daily_quota",
        existing_type=sa.Integer(),
        nullable=False,
        server_default="20",
    )
