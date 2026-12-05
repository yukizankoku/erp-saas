"""audit_log: tambah aksi `purge` (hard delete dari Recycle Bin; CORE-REC-05, #11; ADR 0013)

Hanya mengganti CHECK `ck_audit_log_action` (di induk berpartisi; menurun ke partisi). Tidak ada
perubahan hak: purge hanya berlaku di tabel yang sudah mengizinkan DELETE bagi `app_runtime`
(dicek runtime lewat `has_table_privilege`); tabel lain ditolak dengan `recycle.purge_unsupported`.
Downgrade memasang CHECK lama `NOT VALID`: baris `purge` yang sudah ada tetap utuh (RLS FORCE
mencegah owner mengubahnya tanpa konteks tenant; log append-only), baris baru dibatasi aksi lama.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-05 14:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BASE = (
    "create",
    "update",
    "delete",
    "restore",
    "status_change",
    "approve",
    "reject",
    "print",
    "export",
    "import",
    "login",
    "logout",
    "login_failed",
)
_WITH_PURGE = (*_BASE[:4], "purge", *_BASE[4:])


def _check(actions: tuple[str, ...]) -> str:
    return "action IN (" + ", ".join(repr(a) for a in actions) + ")"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_audit_log_action"), "audit_log", type_="check")
    op.create_check_constraint(op.f("ck_audit_log_action"), "audit_log", _check(_WITH_PURGE))


def downgrade() -> None:
    op.drop_constraint(op.f("ck_audit_log_action"), "audit_log", type_="check")
    op.execute(
        f"ALTER TABLE audit_log ADD CONSTRAINT ck_audit_log_action CHECK ({_check(_BASE)}) NOT VALID"
    )
