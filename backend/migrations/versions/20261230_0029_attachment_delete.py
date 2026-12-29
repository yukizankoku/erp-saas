"""Lampiran: waktu tampil, tanda objek terhapus, dan izin hapus (#319, ADR 0009)

Baris lama tanpa `confirmed_at` memakai `created_at`. Downgrade membuang kedua kolom; berkasnya
tidak berubah.

Revision ID: 0029
Revises: 0028
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.iam.admin_sync import grant_to_admin_roles

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADMIN_PERMISSIONS = ("core.attachments.delete",)


def upgrade() -> None:
    for column in ("confirmed_at", "objects_deleted_at"):
        op.add_column("attachments", sa.Column(column, sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_attachments_tenant_id_cleanup",
        "attachments",
        ["tenant_id", "id"],
        postgresql_where=sa.text("status = 'rejected' AND objects_deleted_at IS NULL"),
    )
    if not op.get_context().as_sql:
        grant_to_admin_roles(op.get_bind(), ADMIN_PERMISSIONS, source="migration:0029")


def downgrade() -> None:
    """Izin Admin tidak dicabut: tidak bisa dibedakan dari yang diberikan tenant sendiri."""
    op.drop_index("ix_attachments_tenant_id_cleanup", table_name="attachments")
    for column in ("objects_deleted_at", "confirmed_at"):
        op.drop_column("attachments", column)
