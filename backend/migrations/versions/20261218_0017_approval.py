"""approval: alur persetujuan berjenjang/bercabang, instance, log aksi (CORE-APV-01..05, 07; #16; ADR 0018)

Enam tabel tenant (BaseRecord) dengan RLS FORCE fail-closed. Hak `app_runtime` (dilewati bila role
belum ada): SELECT, INSERT, UPDATE; `approval_actions` append-only (SELECT, INSERT). Tanpa
DELETE/TRUNCATE (soft delete); `approval_requests` hanya UPDATE per kolom keputusan;
`infra/sql/app_runtime.sql` mencabut ulang (idempoten).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-18 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

TABLES = (
    "approval_flows",
    "approval_flow_versions",
    "approval_flow_routes",
    "approval_flow_levels",
    "approval_requests",
    "approval_actions",
)

GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON approval_flows, approval_flow_versions, approval_flow_routes,
      approval_flow_levels, approval_requests, approval_actions FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE ON approval_flows, approval_flow_versions,
      approval_flow_routes, approval_flow_levels TO app_runtime;
    -- Instance: hanya kolom keputusan yang boleh berubah (snapshot/dokumen/pengaju immutable).
    GRANT SELECT, INSERT ON approval_requests TO app_runtime;
    GRANT UPDATE (status, current_level, decided_at, updated_at, updated_by, version)
      ON approval_requests TO app_runtime;
    GRANT SELECT, INSERT ON approval_actions TO app_runtime;
  END IF;
END
$$
"""

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "approval_flows",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
            ["tenant_id", "company_id"],
            ["companies.tenant_id", "companies.id"],
            name=op.f("fk_approval_flows_tenant_id_companies"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_flows")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_approval_flows_tenant_id_id"),
    )
    op.create_index(
        "uq_approval_flows_scope",
        "approval_flows",
        [
            "tenant_id",
            "document_type",
            sa.literal_column("COALESCE(company_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
        ],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "approval_flow_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("flow_id", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_by", sa.Uuid(), nullable=True),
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
            "status IN ('draft', 'published', 'retired')",
            name=op.f("ck_approval_flow_versions_status"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "flow_id"],
            ["approval_flows.tenant_id", "approval_flows.id"],
            name=op.f("fk_approval_flow_versions_tenant_id_approval_flows"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_flow_versions")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_approval_flow_versions_tenant_id_id"),
    )
    op.create_index(
        "uq_approval_flow_versions_flow_id_published",
        "approval_flow_versions",
        ["tenant_id", "flow_id"],
        unique=True,
        postgresql_where=sa.text("status = 'published' AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_approval_flow_versions_flow_id_version_no",
        "approval_flow_versions",
        ["tenant_id", "flow_id", "version_no"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "approval_flow_routes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("condition", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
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
        sa.CheckConstraint("priority >= 0", name=op.f("ck_approval_flow_routes_priority")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "version_id"],
            ["approval_flow_versions.tenant_id", "approval_flow_versions.id"],
            name=op.f("fk_approval_flow_routes_tenant_id_approval_flow_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_flow_routes")),
        sa.UniqueConstraint(
            "tenant_id", "version_id", "id", name="uq_approval_flow_routes_tenant_id_version_id_id"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_approval_flow_routes_tenant_id_id"),
    )
    op.create_index(
        "uq_approval_flow_routes_version_id_default",
        "approval_flow_routes",
        ["tenant_id", "version_id"],
        unique=True,
        postgresql_where=sa.text("condition IS NULL AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_approval_flow_routes_version_id_priority",
        "approval_flow_routes",
        ["tenant_id", "version_id", "priority"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "approval_flow_levels",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("route_id", sa.Uuid(), nullable=False),
        sa.Column("level_no", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("approver_type", sa.String(length=16), nullable=False),
        sa.Column("approver_membership_id", sa.Uuid(), nullable=True),
        sa.Column("approver_role_id", sa.Uuid(), nullable=True),
        sa.Column("approver_ref", sa.String(length=64), nullable=True),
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
            "(approver_type = 'user' AND approver_membership_id IS NOT NULL AND approver_role_id IS NULL AND approver_ref IS NULL) OR (approver_type = 'role' AND approver_role_id IS NOT NULL AND approver_membership_id IS NULL AND approver_ref IS NULL) OR (approver_type IN ('position', 'supervisor') AND approver_ref IS NOT NULL AND approver_membership_id IS NULL AND approver_role_id IS NULL)",
            name=op.f("ck_approval_flow_levels_approver_source"),
        ),
        sa.CheckConstraint(
            "approver_type IN ('user', 'role', 'position', 'supervisor')",
            name=op.f("ck_approval_flow_levels_approver_type"),
        ),
        sa.CheckConstraint("level_no >= 1", name=op.f("ck_approval_flow_levels_level_no")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "approver_membership_id"],
            ["iam_memberships.tenant_id", "iam_memberships.id"],
            name=op.f("fk_approval_flow_levels_tenant_id_iam_memberships"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "approver_role_id"],
            ["iam_roles.tenant_id", "iam_roles.id"],
            name=op.f("fk_approval_flow_levels_tenant_id_iam_roles"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "route_id"],
            ["approval_flow_routes.tenant_id", "approval_flow_routes.id"],
            name=op.f("fk_approval_flow_levels_tenant_id_approval_flow_routes"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_flow_levels")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_approval_flow_levels_tenant_id_id"),
    )
    op.create_index(
        "uq_approval_flow_levels_route_id_level_no",
        "approval_flow_levels",
        ["tenant_id", "route_id", "level_no"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "approval_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("flow_version_id", sa.Uuid(), nullable=False),
        sa.Column("route_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column("current_level", sa.Integer(), nullable=False),
        sa.Column("level_count", sa.Integer(), nullable=False),
        sa.Column("submitted_by", sa.Uuid(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "context_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "route_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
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
            "status IN ('pending', 'approved', 'rejected', 'returned', 'cancelled')",
            name=op.f("ck_approval_requests_status"),
        ),
        sa.CheckConstraint(
            "current_level >= 1 AND current_level <= level_count",
            name=op.f("ck_approval_requests_level_range"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["companies.tenant_id", "companies.id"],
            name=op.f("fk_approval_requests_tenant_id_companies"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "flow_version_id"],
            ["approval_flow_versions.tenant_id", "approval_flow_versions.id"],
            name=op.f("fk_approval_requests_tenant_id_approval_flow_versions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "flow_version_id", "route_id"],
            [
                "approval_flow_routes.tenant_id",
                "approval_flow_routes.version_id",
                "approval_flow_routes.id",
            ],
            name=op.f("fk_approval_requests_route_same_version"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_requests")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_approval_requests_tenant_id_id"),
    )
    op.create_index(
        "ix_approval_requests_tenant_id_document",
        "approval_requests",
        ["tenant_id", "document_type", "document_id"],
        unique=False,
    )
    op.create_index(
        "uq_approval_requests_document_pending",
        "approval_requests",
        ["tenant_id", "document_type", "document_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending' AND deleted_at IS NULL"),
    )
    op.create_table(
        "approval_actions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("level_no", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.Uuid(), nullable=True),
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
            "action IN ('submit', 'approve', 'reject', 'return', 'comment', 'cancel')",
            name=op.f("ck_approval_actions_action"),
        ),
        sa.CheckConstraint(
            "char_length(comment) <= 2000", name=op.f("ck_approval_actions_comment_length")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["approval_requests.tenant_id", "approval_requests.id"],
            name=op.f("fk_approval_actions_tenant_id_approval_requests"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_actions")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_approval_actions_tenant_id_id"),
    )
    op.create_index(
        "ix_approval_actions_tenant_id_request_id",
        "approval_actions",
        ["tenant_id", "request_id"],
        unique=False,
    )
    op.create_index(
        "uq_approval_actions_tenant_id_idempotency_key",
        "approval_actions",
        ["tenant_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    for table in TABLES:
        enable_tenant_rls(table)
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    for table in reversed(TABLES):
        disable_tenant_rls(table)
    op.drop_index(
        "uq_approval_actions_tenant_id_idempotency_key",
        table_name="approval_actions",
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.drop_index("ix_approval_actions_tenant_id_request_id", table_name="approval_actions")
    op.drop_table("approval_actions")
    op.drop_index(
        "uq_approval_requests_document_pending",
        table_name="approval_requests",
        postgresql_where=sa.text("status = 'pending' AND deleted_at IS NULL"),
    )
    op.drop_index("ix_approval_requests_tenant_id_document", table_name="approval_requests")
    op.drop_table("approval_requests")
    op.drop_index(
        "uq_approval_flow_levels_route_id_level_no",
        table_name="approval_flow_levels",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("approval_flow_levels")
    op.drop_index(
        "uq_approval_flow_routes_version_id_priority",
        table_name="approval_flow_routes",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_approval_flow_routes_version_id_default",
        table_name="approval_flow_routes",
        postgresql_where=sa.text("condition IS NULL AND deleted_at IS NULL"),
    )
    op.drop_table("approval_flow_routes")
    op.drop_index(
        "uq_approval_flow_versions_flow_id_version_no",
        table_name="approval_flow_versions",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_approval_flow_versions_flow_id_published",
        table_name="approval_flow_versions",
        postgresql_where=sa.text("status = 'published' AND deleted_at IS NULL"),
    )
    op.drop_table("approval_flow_versions")
    op.drop_index(
        "uq_approval_flows_scope",
        table_name="approval_flows",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("approval_flows")
