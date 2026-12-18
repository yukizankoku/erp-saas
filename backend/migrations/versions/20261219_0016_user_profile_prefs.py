"""user profile prefs: kolom locale & timezone pada users (CORE-IAM profil, #65, #18)

Kolom nullable pada tabel global `users` (NULL = pakai default company/browser). Hak `app_runtime`
tidak berubah (UPDATE pada users sudah diberikan migrasi 0003).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-19 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("locale", sa.String(length=10), nullable=True))
    op.add_column("users", sa.Column("timezone", sa.String(length=64), nullable=True))
    op.create_check_constraint(
        op.f("ck_users_locale"), "users", "locale IS NULL OR locale IN ('id', 'en')"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_users_locale"), "users", type_="check")
    op.drop_column("users", "timezone")
    op.drop_column("users", "locale")
