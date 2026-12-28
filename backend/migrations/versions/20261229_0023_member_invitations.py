"""Undangan anggota (#65, CORE-IAM-01; ADR 0008 §11)

- `iam_memberships`: status `invited`; `user_id` boleh NULL hanya untuk status itu (CHECK
  `invited_without_user`). Baris yang ada tidak berubah.
- Tabel `iam_invitations` (tenant, RLS + FORCE): hash token email & tautan, masa berlaku, dan
  pembuatnya.

Downgrade menghapus undangan yang belum diterima beserta membership `invited`-nya (tidak bisa
disimpan di skema lama); member yang sudah menerima undangan tetap ada.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-29 03:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUS, INVITED_USER = "ck_iam_memberships_status", "ck_iam_memberships_invited_without_user"


def upgrade() -> None:
    op.drop_constraint(op.f(STATUS), "iam_memberships", type_="check")
    op.create_check_constraint(
        op.f(STATUS), "iam_memberships", "status IN ('active', 'inactive', 'invited')"
    )
    op.alter_column("iam_memberships", "user_id", existing_type=sa.Uuid(), nullable=True)
    op.create_check_constraint(
        op.f(INVITED_USER), "iam_memberships", "(status = 'invited') = (user_id IS NULL)"
    )
    op.create_table(
        "iam_invitations",
        sa.Column("membership_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("email_token_hash", sa.LargeBinary(length=32), nullable=True),
        sa.Column("email_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email_issued_by", sa.Uuid(), nullable=True),
        sa.Column("link_token_hash", sa.LargeBinary(length=32), nullable=True),
        sa.Column("link_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("link_issued_by", sa.Uuid(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_via", sa.String(length=8), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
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
            "accepted_via IS NULL OR accepted_via IN ('email', 'link')",
            name=op.f("ck_iam_invitations_accepted_via"),
        ),
        sa.CheckConstraint(
            "(accepted_at IS NULL) = (accepted_via IS NULL)",
            name=op.f("ck_iam_invitations_accepted_together"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["iam_memberships.tenant_id", "iam_memberships.id"],
            name=op.f("fk_iam_invitations_tenant_id_iam_memberships"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_invitations")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_iam_invitations_tenant_id_id"),
    )
    op.create_index(
        "uq_iam_invitations_tenant_id_email",
        "iam_invitations",
        ["tenant_id", "email"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND accepted_at IS NULL"),
    )
    op.create_index(
        "uq_iam_invitations_tenant_id_membership_id",
        "iam_invitations",
        ["tenant_id", "membership_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    enable_tenant_rls("iam_invitations")


def downgrade() -> None:
    disable_tenant_rls("iam_invitations")
    op.drop_table("iam_invitations")
    # Pemilik tabel tunduk pada FORCE RLS: dilepas sebentar agar undangan semua tenant terhapus.
    op.execute("ALTER TABLE iam_memberships NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM iam_memberships WHERE user_id IS NULL")  # role & scope ikut (CASCADE)
    op.execute("ALTER TABLE iam_memberships FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f(INVITED_USER), "iam_memberships", type_="check")
    op.alter_column("iam_memberships", "user_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_constraint(op.f(STATUS), "iam_memberships", type_="check")
    op.create_check_constraint(op.f(STATUS), "iam_memberships", "status IN ('active', 'inactive')")
