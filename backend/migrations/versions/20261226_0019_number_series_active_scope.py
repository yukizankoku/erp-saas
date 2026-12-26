"""Scope seri penomoran unik hanya untuk seri aktif (ADR 0011 §1, issue #183).

Revision ID: 0019
Revises: 0018
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "uq_number_series_scope"
_COLUMNS = ["tenant_id", "company_id", "branch_id", "doc_type", "device_id"]

# Bangun index lama lebih dulu dengan nama sementara: pembuatan index melihat semua baris (RLS
# tidak berlaku, beda dengan SELECT), dan bila gagal tidak ada apa pun yang berubah.
_BUILD_OLD_INDEX = f"""
DO $$
BEGIN
    CREATE UNIQUE INDEX {_INDEX}_old ON number_series ({", ".join(_COLUMNS)})
        NULLS NOT DISTINCT WHERE deleted_at IS NULL;
EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'downgrade 0019 ditolak: ada seri penomoran (aktif dan nonaktif) dengan scope '
        'yang sama. Selesaikan duplikatnya lebih dulu; tidak ada data yang diubah.';
END $$
"""


def _create(where: str) -> None:
    op.create_index(
        _INDEX,
        "number_series",
        _COLUMNS,
        unique=True,
        postgresql_where=sa.text(where),
        postgresql_nulls_not_distinct=True,
    )


def upgrade() -> None:
    op.drop_index(_INDEX, table_name="number_series")
    _create("deleted_at IS NULL AND active")


def downgrade() -> None:
    op.execute(_BUILD_OLD_INDEX)
    op.drop_index(_INDEX, table_name="number_series")
    op.execute(f"ALTER INDEX {_INDEX}_old RENAME TO {_INDEX}")
