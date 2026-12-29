"""Tanda email akun terbukti milik penggunanya (#289, CORE-IAM; ADR 0006 §6)

- `users.email_verified_at` (nullable). Reset password pada akun yang emailnya belum terbukti ikut
  melepas MFA.
- Akun yang sudah ada dianggap terbukti, supaya MFA-nya tidak ikut lepas saat reset. Kecuali akun
  yang dibuat lewat tautan undangan salinan: dibuat setelah undangannya, dan undangan itu diterima
  lewat jalur `link`.

Revision ID: 0024
Revises: 0023
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_TABLES = ("iam_memberships", "iam_invitations")

BACKFILL = """
UPDATE users u SET email_verified_at = now()
WHERE NOT EXISTS (
    SELECT 1 FROM iam_invitations i
    JOIN iam_memberships m ON m.tenant_id = i.tenant_id AND m.id = i.membership_id
    WHERE m.user_id = u.id AND i.accepted_via = 'link' AND u.created_at >= i.created_at
)
"""


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True)
    )
    # Pemilik tabel tunduk pada FORCE RLS: dilepas sebentar agar undangan semua tenant terbaca.
    # Tanpa ini akun dari tautan salinan ikut ditandai terbukti.
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(BACKFILL)
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_column("users", "email_verified_at")
