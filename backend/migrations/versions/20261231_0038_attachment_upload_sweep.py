"""Lampiran: tanda sisa objek unggahan sudah disapu dan kunci objek tiket luar (#247, ADR 0009)

Baris `ready` lama bernilai NULL, jadi GC menyapunya sekali. Downgrade membuang kedua kolom dan
indeksnya; berkasnya tidak berubah.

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
    op.add_column("attachments", sa.Column("external_key", sa.String(512), nullable=True))
    op.create_index(
        "ix_attachments_tenant_id_external_key",
        "attachments",
        ["tenant_id", "external_key"],
        postgresql_where=sa.text("external_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_attachments_tenant_id_external_key", table_name="attachments")
    op.drop_column("attachments", "external_key")
    op.drop_index("ix_attachments_tenant_id_upload_sweep", table_name="attachments")
    op.drop_column("attachments", "upload_deleted_at")
