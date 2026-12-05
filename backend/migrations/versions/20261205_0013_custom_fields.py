"""custom_field_definitions + indeks GIN custom_fields (CORE-DYN-01..05, #14; ADR 0014)

Tabel tenant `custom_field_definitions` (BaseRecord, RLS FORCE). `company_id` NULL = level tenant.
Grants `app_runtime` (dilewati bila role belum ada): SELECT, INSERT, UPDATE — tanpa DELETE/TRUNCATE
(soft delete; key terhapus dicadangkan). `infra/sql/app_runtime.sql` mencabut ulang (idempoten).
Satu indeks GIN `jsonb_path_ops` pada `custom_fields` tiap tabel customizable (filter `@>`); tanpa
DDL dari runtime. (`down_revision` 0011: 0012 dipakai PR lain, lihat ADR 0014.)

Revision ID: 0013
Revises: 0011
Create Date: 2026-12-05 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0013"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CUSTOMIZABLE_TABLES = ("companies", "branches", "warehouses")
FIELD_TYPES = (
    "text",
    "integer",
    "decimal",
    "money",
    "date",
    "datetime",
    "boolean",
    "choice",
    "multi_choice",
    "relation",
    "file",
)

GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON custom_field_definitions FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE ON custom_field_definitions TO app_runtime;
  END IF;
END
$$
"""

# RLS + indeks GIN (ADR 0014 §6, temuan implementasi): operator `@>` (`jsonb_contains`) tidak
# LEAKPROOF, sehingga di tabel ber-RLS planner tidak boleh memakainya sebagai kondisi indeks —
# GIN tak pernah dipakai oleh role aplikasi. Menandai fungsi itu LEAKPROOF (aman: hanya
# membandingkan dua nilai, tak pernah melempar error dari isi data) butuh superuser, jadi dilakukan
# bila role migrasi superuser; selain itu dilewati (filter tetap benar, hanya memakai indeks tenant
# lalu menyaring). Hanya memengaruhi database ini (pg_proc per database).
LEAKPROOF_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = current_user AND rolsuper) THEN
    ALTER FUNCTION pg_catalog.jsonb_contains(jsonb, jsonb) LEAKPROOF;
  ELSE
    RAISE NOTICE 'jsonb_contains not marked LEAKPROOF (superuser required): '
      'custom field filters will not use the GIN indexes under RLS';
  END IF;
END
$$
"""
NOT_LEAKPROOF_SQL = LEAKPROOF_SQL.replace("LEAKPROOF;", "NOT LEAKPROOF;").replace(
    "not marked LEAKPROOF", "left unchanged"
)


def upgrade() -> None:
    op.create_table(
        "custom_field_definitions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("model_key", sa.String(length=64), nullable=False),
        sa.Column("field_key", sa.String(length=40), nullable=False),
        sa.Column("field_type", sa.String(length=16), nullable=False),
        sa.Column("label", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "help_text",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "default_value",
            postgresql.JSONB(none_as_null=True, astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("filterable", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("tab", sa.String(length=64), nullable=True),
        sa.Column("section", sa.String(length=64), nullable=True),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("visible_role_ids", sa.ARRAY(sa.Uuid()), nullable=True),
        sa.Column("editable_role_ids", sa.ARRAY(sa.Uuid()), nullable=True),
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
            "field_key ~ '^[a-z][a-z0-9_]{0,39}$'",
            name=op.f("ck_custom_field_definitions_field_key"),
        ),
        sa.CheckConstraint(
            "field_type IN (" + ", ".join(f"'{t}'" for t in FIELD_TYPES) + ")",
            name=op.f("ck_custom_field_definitions_field_type"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["companies.tenant_id", "companies.id"],
            name=op.f("fk_custom_field_definitions_tenant_id_companies"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_custom_field_definitions")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_custom_field_definitions_tenant_id_id"),
    )
    op.create_index(
        "uq_custom_field_definitions_scope",
        "custom_field_definitions",
        ["tenant_id", "model_key", "field_key", "company_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.create_index(
        "ix_custom_field_definitions_tenant_id_model_key",
        "custom_field_definitions",
        ["tenant_id", "model_key"],
    )
    enable_tenant_rls("custom_field_definitions")
    op.execute(GRANTS_SQL)
    for table in CUSTOMIZABLE_TABLES:
        op.create_index(
            f"ix_{table}_custom_fields",
            table,
            ["custom_fields"],
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        )
    op.execute(LEAKPROOF_SQL)


def downgrade() -> None:
    op.execute(NOT_LEAKPROOF_SQL)
    for table in reversed(CUSTOMIZABLE_TABLES):
        op.drop_index(
            f"ix_{table}_custom_fields",
            table_name=table,
            postgresql_using="gin",
            postgresql_ops={"custom_fields": "jsonb_path_ops"},
        )
    disable_tenant_rls("custom_field_definitions")
    op.drop_index(
        "ix_custom_field_definitions_tenant_id_model_key",
        table_name="custom_field_definitions",
    )
    op.drop_index(
        "uq_custom_field_definitions_scope",
        table_name="custom_field_definitions",
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.drop_table("custom_field_definitions")
