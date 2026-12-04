"""tenant_modules: aktivasi modul per tenant/company (CORE-MOD-02, #8; ADR 0012)

Satu tabel tenant (BaseRecord) dengan RLS FORCE. `company_id` NULL = level tenant. Grants
`app_runtime` (dilewati bila role belum ada): SELECT, INSERT, UPDATE — tanpa DELETE/TRUNCATE
(soft delete). `infra/sql/app_runtime.sql` mencabut ulang DELETE/TRUNCATE (idempoten).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-05 13:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON tenant_modules FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE ON tenant_modules TO app_runtime;
  END IF;
END
$$
"""


def upgrade() -> None:
    op.create_table(
        "tenant_modules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("module_key", sa.String(length=32), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "source", sa.String(length=8), server_default=sa.text("'manual'"), nullable=False
        ),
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
        sa.CheckConstraint("source IN ('manual', 'plan')", name=op.f("ck_tenant_modules_source")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["companies.tenant_id", "companies.id"],
            name=op.f("fk_tenant_modules_tenant_id_companies"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_modules")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_tenant_modules_tenant_id_id"),
    )
    op.create_index(
        "uq_tenant_modules_scope",
        "tenant_modules",
        ["tenant_id", "module_key", "company_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    enable_tenant_rls("tenant_modules")
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    disable_tenant_rls("tenant_modules")
    op.drop_index(
        "uq_tenant_modules_scope",
        table_name="tenant_modules",
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.drop_table("tenant_modules")
