"""Role aplikasi tanpa DELETE pada tabel `iam_*` (#408, CORE-IAM; ADR 0008)

Peran, keanggotaan, cakupan akses, dan undangan hanya di-soft-delete oleh aplikasi. Hak DELETE
bawaan (`ALTER DEFAULT PRIVILEGES`) dicabut supaya riwayat akses tidak bisa hilang lewat role itu.
Baris cakupan tetap ikut terhapus bersama company yang di-purge: FK CASCADE berjalan sebagai pemilik
tabel. `infra/sql/app_runtime.sql` mencabut ulang setelah GRANT massalnya. Tidak ada data berubah.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-31 04:40:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "iam_roles",
    "iam_memberships",
    "iam_membership_roles",
    "iam_membership_scopes",
    "iam_invitations",
)


def _for_runtime_role(statement: str) -> str:
    return f"""
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    {statement};
  END IF;
END $$
"""


def upgrade() -> None:
    op.execute(
        _for_runtime_role(f"REVOKE DELETE, TRUNCATE ON {', '.join(TABLES)} FROM app_runtime")
    )


def downgrade() -> None:
    op.execute(_for_runtime_role(f"GRANT DELETE ON {', '.join(TABLES)} TO app_runtime"))
