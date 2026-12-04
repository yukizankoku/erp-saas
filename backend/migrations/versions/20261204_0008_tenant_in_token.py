"""tenant_in_token: tenant aktif per sesi + penemuan tenant milik user (ADR 0008 §4, #3B)

- `auth_sessions.active_tenant_id` (UUID NULL, FK `tenants.id` ON DELETE SET NULL): penunjuk tenant
  yang diterbitkan ke klaim `tid`; nama sengaja bukan `tenant_id` (tabel global, bukan data tenant).
- `mfa_challenges.requested_tenant_id` (UUID NULL, tanpa FK): tenant yang diminta saat login MFA,
  dibawa sampai token akhir; keanggotaan dicek ulang saat token diterbitkan.
- Policy RLS permissive FOR SELECT `self_membership_select` di `iam_memberships`: baris milik user
  yang GUC transaction-local `app.self_user_id`-nya cocok. Hanya diset oleh satu fungsi service
  (`app/modules/iam/tenant_access.py`); tanpa GUC → NULL → tidak membuka baris apa pun.

Revision ID: 0008
Revises: 0006
Create Date: 2026-12-04 19:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SELF_POLICY = "self_membership_select"
SELF_PREDICATE = "user_id = NULLIF(current_setting('app.self_user_id', true), '')::uuid"


def upgrade() -> None:
    op.add_column("auth_sessions", sa.Column("active_tenant_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_auth_sessions_active_tenant_id_tenants"),
        "auth_sessions",
        "tenants",
        ["active_tenant_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        op.f("ix_auth_sessions_active_tenant_id"),
        "auth_sessions",
        ["active_tenant_id"],
        postgresql_where=sa.text("active_tenant_id IS NOT NULL"),
    )
    op.add_column("mfa_challenges", sa.Column("requested_tenant_id", sa.Uuid(), nullable=True))
    op.execute(
        f"CREATE POLICY {SELF_POLICY} ON iam_memberships AS PERMISSIVE FOR SELECT "
        f"USING ({SELF_PREDICATE})"
    )


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS {SELF_POLICY} ON iam_memberships")
    op.drop_column("mfa_challenges", "requested_tenant_id")
    op.drop_index(op.f("ix_auth_sessions_active_tenant_id"), table_name="auth_sessions")
    op.drop_constraint(
        op.f("fk_auth_sessions_active_tenant_id_tenants"), "auth_sessions", type_="foreignkey"
    )
    op.drop_column("auth_sessions", "active_tenant_id")
