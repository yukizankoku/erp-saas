"""attachments: lampiran polimorfik per record (CORE-ATT-01..04, #12; ADR 0009)

Tabel tenant (BaseRecord) dengan RLS FORCE. Grants `app_runtime` (dilewati bila role belum ada):
SELECT, INSERT, UPDATE saja — tanpa DELETE/TRUNCATE (hapus = soft delete; objek storage dihapus
service). `infra/sql/app_runtime.sql` mencabut ulang DELETE/TRUNCATE.

PERLU REBASE: revision 0005/0006 dipakai PR terbuka #63/#64. Migrasi ini sementara
`down_revision = "0004"`; setelah PR itu merge, ubah `down_revision` ke head terbaru
(dan nama file/urutan bila perlu) agar Alembic tetap punya satu head.

Revision ID: 0007
Revises: 0004
Create Date: 2026-12-03 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0007"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON attachments FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE ON attachments TO app_runtime;
  END IF;
END
$$
"""


def upgrade() -> None:
    op.create_table(
        "attachments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("parent_model", sa.String(length=64), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("content_type", sa.String(length=127), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("uploaded_by", sa.Uuid(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column("reject_reason", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.Uuid(), nullable=True),
        sa.Column("delete_batch_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "custom_fields",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_attachments_size_positive")),
        sa.CheckConstraint(
            "status IN ('pending', 'ready', 'rejected')", name=op.f("ck_attachments_status")
        ),
        sa.CheckConstraint(
            "status <> 'ready' OR (content_type IS NOT NULL AND sha256 IS NOT NULL)",
            name=op.f("ck_attachments_ready_has_metadata"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_attachments_tenant_id_tenants"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attachments")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_attachments_tenant_id_id"),
    )
    op.create_index(
        "ix_attachments_tenant_id_parent",
        "attachments",
        ["tenant_id", "parent_model", "parent_id"],
        unique=False,
    )
    op.create_index(
        "ix_attachments_tenant_id_status", "attachments", ["tenant_id", "status"], unique=False
    )
    op.create_index(
        "uq_attachments_tenant_id_storage_key",
        "attachments",
        ["tenant_id", "storage_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    enable_tenant_rls("attachments")
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    disable_tenant_rls("attachments")
    op.drop_index("uq_attachments_tenant_id_storage_key", table_name="attachments")
    op.drop_index("ix_attachments_tenant_id_status", table_name="attachments")
    op.drop_index("ix_attachments_tenant_id_parent", table_name="attachments")
    op.drop_table("attachments")
