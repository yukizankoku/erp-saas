"""Lampiran: tanda sisa objek unggahan sudah disapu (#247, ADR 0009)

Baris `ready` lama bernilai NULL, jadi GC menyapunya sekali. Downgrade membuang kolom dan indeksnya;
berkasnya tidak berubah.

Revision ID: 0038
Revises: 0037
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "attachments", sa.Column("upload_deleted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        "ix_attachments_tenant_id_upload_sweep",
        "attachments",
        ["tenant_id", "id"],
        postgresql_where=sa.text("status = 'ready' AND upload_deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_attachments_tenant_id_upload_sweep", table_name="attachments")
    op.drop_column("attachments", "upload_deleted_at")
