"""iam: keanggotaan tenant, role, assignment role & scope (CORE-IAM-01/03/05; ADR 0008 §2)

Empat tabel tenant (RLS + FORCE) + `UNIQUE (tenant_id, company_id, id)` di `warehouses` (target
FK komposit scope gudang). Hak `app_runtime` = DML standar dari `ALTER DEFAULT PRIVILEGES`.
Tabel hanya berisi data tenant: downgrade membuang seluruh keanggotaan/role (destruktif; dev saja).

Revision ID: 0006
Revises: 0005 (semula 0004; disambung setelah 0007 dan 0005)
Create Date: 2026-12-02 17:17:08.693866
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        op.f("uq_warehouses_tenant_id_company_id_id"),
        "warehouses",
        ["tenant_id", "company_id", "id"],
    )
    op.create_table(
        "iam_memberships",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'active'"), nullable=False
        ),
        sa.Column("scope_all", sa.Boolean(), server_default=sa.text("false"), nullable=False),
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
            "status IN ('active', 'inactive')", name=op.f("ck_iam_memberships_status")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_iam_memberships_tenant_id_tenants"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_iam_memberships_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_memberships")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_iam_memberships_tenant_id_id"),
    )
    op.create_index("ix_iam_memberships_user_id", "iam_memberships", ["user_id"], unique=False)
    op.create_index(
        "uq_iam_memberships_tenant_id_user_id",
        "iam_memberships",
        ["tenant_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    enable_tenant_rls("iam_memberships")
    op.create_table(
        "iam_roles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("template_key", sa.String(length=32), nullable=True),
        sa.Column("grants_all", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "permissions",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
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
        sa.CheckConstraint(
            "NOT grants_all OR (template_key IS NOT NULL AND template_key = 'owner')",
            name=op.f("ck_iam_roles_grants_all_owner_only"),
        ),
        sa.CheckConstraint(
            "cardinality(permissions) <= 2000", name=op.f("ck_iam_roles_permissions_max")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_iam_roles_tenant_id_tenants"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_roles")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_iam_roles_tenant_id_id"),
    )
    op.create_index(
        "uq_iam_roles_tenant_id_lower_name",
        "iam_roles",
        ["tenant_id", sa.literal_column("lower(name)")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_iam_roles_tenant_id_template_key",
        "iam_roles",
        ["tenant_id", "template_key"],
        unique=True,
        postgresql_where=sa.text("template_key IS NOT NULL AND deleted_at IS NULL"),
    )
    enable_tenant_rls("iam_roles")
    op.create_table(
        "iam_membership_roles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("membership_id", sa.Uuid(), nullable=False),
        sa.Column("role_id", sa.Uuid(), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["iam_memberships.tenant_id", "iam_memberships.id"],
            name=op.f("fk_iam_membership_roles_tenant_id_iam_memberships"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "role_id"],
            ["iam_roles.tenant_id", "iam_roles.id"],
            name=op.f("fk_iam_membership_roles_tenant_id_iam_roles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_membership_roles")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_iam_membership_roles_tenant_id_id"),
    )
    op.create_index(
        "ix_iam_membership_roles_tenant_id_role_id",
        "iam_membership_roles",
        ["tenant_id", "role_id"],
        unique=False,
    )
    op.create_index(
        "uq_iam_membership_roles_tenant_id_membership_id_role_id",
        "iam_membership_roles",
        ["tenant_id", "membership_id", "role_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    enable_tenant_rls("iam_membership_roles")
    op.create_table(
        "iam_membership_scopes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("membership_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("branch_id", sa.Uuid(), nullable=True),
        sa.Column("warehouse_id", sa.Uuid(), nullable=True),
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
            "branch_id IS NULL OR warehouse_id IS NULL",
            name=op.f("ck_iam_membership_scopes_branch_or_warehouse"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id", "branch_id"],
            ["branches.tenant_id", "branches.company_id", "branches.id"],
            name="fk_iam_membership_scopes_branch_same_company",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id", "warehouse_id"],
            ["warehouses.tenant_id", "warehouses.company_id", "warehouses.id"],
            name="fk_iam_membership_scopes_warehouse_same_company",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["companies.tenant_id", "companies.id"],
            name=op.f("fk_iam_membership_scopes_tenant_id_companies"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["iam_memberships.tenant_id", "iam_memberships.id"],
            name=op.f("fk_iam_membership_scopes_tenant_id_iam_memberships"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_membership_scopes")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_iam_membership_scopes_tenant_id_id"),
    )
    op.create_index(
        "ix_iam_membership_scopes_tenant_id_company_id",
        "iam_membership_scopes",
        ["tenant_id", "company_id"],
        unique=False,
    )
    op.create_index(
        "uq_iam_membership_scopes_tenant_id_membership_id_target",
        "iam_membership_scopes",
        ["tenant_id", "membership_id", "company_id", "branch_id", "warehouse_id"],
        unique=True,
        postgresql_nulls_not_distinct=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    enable_tenant_rls("iam_membership_scopes")


def downgrade() -> None:
    op.drop_index(
        "uq_iam_membership_scopes_tenant_id_membership_id_target",
        table_name="iam_membership_scopes",
        postgresql_nulls_not_distinct=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "ix_iam_membership_scopes_tenant_id_company_id", table_name="iam_membership_scopes"
    )
    disable_tenant_rls("iam_membership_scopes")
    op.drop_table("iam_membership_scopes")
    op.drop_index(
        "uq_iam_membership_roles_tenant_id_membership_id_role_id",
        table_name="iam_membership_roles",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_iam_membership_roles_tenant_id_role_id", table_name="iam_membership_roles")
    disable_tenant_rls("iam_membership_roles")
    op.drop_table("iam_membership_roles")
    op.drop_index(
        "uq_iam_roles_tenant_id_template_key",
        table_name="iam_roles",
        postgresql_where=sa.text("template_key IS NOT NULL AND deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_iam_roles_tenant_id_lower_name",
        table_name="iam_roles",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    disable_tenant_rls("iam_roles")
    op.drop_table("iam_roles")
    op.drop_index(
        "uq_iam_memberships_tenant_id_user_id",
        table_name="iam_memberships",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_iam_memberships_user_id", table_name="iam_memberships")
    disable_tenant_rls("iam_memberships")
    op.drop_table("iam_memberships")
    op.drop_constraint(op.f("uq_warehouses_tenant_id_company_id_id"), "warehouses", type_="unique")
