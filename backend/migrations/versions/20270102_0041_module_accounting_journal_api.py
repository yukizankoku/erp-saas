"""Izin jurnal manual dan pemetaan peran untuk role Admin, serta indeks daftar jurnal (#425)

Downgrade hanya menghapus indeks: izin yang sudah diberikan tidak dicabut (sama dengan migrasi
sinkronisasi lain).

Revision ID: 0041
Revises: 0040
"""

from collections.abc import Sequence

from alembic import context, op

from app.core.iam.admin_sync import grant_to_admin_roles

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADMIN_PERMISSIONS = (
    "accounting.account_role.configure",
    "accounting.account_role.view",
    "accounting.journal.approve",
    "accounting.journal.configure",
    "accounting.journal.create",
    "accounting.journal.delete",
    "accounting.journal.edit",
    "accounting.journal.view",
)


def upgrade() -> None:
    op.create_index(
        "ix_accounting_journals_status",
        "accounting_journals",
        ["tenant_id", "company_id", "status", "entry_date"],
    )
    op.create_index(
        "ix_accounting_journals_source_type",
        "accounting_journals",
        ["tenant_id", "source_type"],
    )
    if not context.is_offline_mode():
        grant_to_admin_roles(op.get_bind(), ADMIN_PERMISSIONS, source="migration:0041")


def downgrade() -> None:
    op.drop_index("ix_accounting_journals_source_type", "accounting_journals")
    op.drop_index("ix_accounting_journals_status", "accounting_journals")
