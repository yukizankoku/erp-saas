"""Foto profil pengguna (#65, CORE-IAM-01; ADR 0008 §12)

- `user_photos`: JPEG kecil per akun, tabel global seperti `users` (tanpa tenant, tanpa RLS).
- `users.photo_updated_at` (nullable): ada-tidaknya foto dan penanda versinya.

`app_runtime` memegang DELETE: menghapus foto benar-benar membuang datanya.

Revision ID: 0025
Revises: 0024
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON user_photos FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE, DELETE ON user_photos TO app_runtime;
  END IF;
END $$
"""


def upgrade() -> None:
    op.add_column("users", sa.Column("photo_updated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "user_photos",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint("octet_length(data) <= 102400", name=op.f("ck_user_photos_size")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_photos_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_user_photos")),
    )
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    op.drop_table("user_photos")
    op.drop_column("users", "photo_updated_at")
