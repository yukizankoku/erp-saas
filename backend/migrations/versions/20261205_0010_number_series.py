"""number_series: seri & counter penomoran dokumen (CORE-SEQ-01/02, #15; ADR 0011)

Dua tabel tenant (BaseRecord) dengan RLS FORCE. Grants `app_runtime` (dilewati bila role belum
ada): SELECT, INSERT, UPDATE saja — tanpa DELETE/TRUNCATE (soft delete; counter tak pernah dihapus).
`infra/sql/app_runtime.sql` mencabut ulang DELETE/TRUNCATE (idempoten).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-05 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON number_series, number_series_counters FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE ON number_series, number_series_counters TO app_runtime;
  END IF;
END
$$
"""


def upgrade() -> None:
    op.create_table(
        "number_series",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("branch_id", sa.Uuid(), nullable=True),
        sa.Column("doc_type", sa.String(length=64), nullable=False),
        sa.Column("pattern", sa.String(length=100), nullable=False),
        sa.Column(
            "reset_period", sa.String(length=8), server_default=sa.text("'never'"), nullable=False
        ),
        sa.Column("gapless", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("device_id", sa.String(length=64), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
        sa.CheckConstraint(
            "reset_period IN ('never', 'yearly', 'monthly')",
            name=op.f("ck_number_series_reset_period"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id", "branch_id"],
            ["branches.tenant_id", "branches.company_id", "branches.id"],
            name="fk_number_series_branch_same_company",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["companies.tenant_id", "companies.id"],
            name=op.f("fk_number_series_tenant_id_companies"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_number_series")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_number_series_tenant_id_id"),
    )
    op.create_index(
        "uq_number_series_scope",
        "number_series",
        ["tenant_id", "company_id", "branch_id", "doc_type", "device_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.create_table(
        "number_series_counters",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("series_id", sa.Uuid(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("next_value", sa.BigInteger(), nullable=False),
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
        sa.CheckConstraint(
            "next_value >= 1", name=op.f("ck_number_series_counters_next_value_positive")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "series_id"],
            ["number_series.tenant_id", "number_series.id"],
            name=op.f("fk_number_series_counters_tenant_id_number_series"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_number_series_counters")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_number_series_counters_tenant_id_id"),
    )
    op.create_index(
        "uq_number_series_counters_tenant_id_series_id_period_key",
        "number_series_counters",
        ["tenant_id", "series_id", "period_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    for table in ("number_series", "number_series_counters"):
        enable_tenant_rls(table)
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    disable_tenant_rls("number_series_counters")
    op.drop_index(
        "uq_number_series_counters_tenant_id_series_id_period_key",
        table_name="number_series_counters",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("number_series_counters")
    op.drop_index(
        "uq_number_series_scope",
        table_name="number_series",
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    disable_tenant_rls("number_series")
    op.drop_table("number_series")
