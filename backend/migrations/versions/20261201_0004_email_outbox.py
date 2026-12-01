"""email_outbox: outbox email global (CORE-IAM-02, #59; ADR 0006 §6)

Tabel GLOBAL (tanpa tenant_id/RLS): email transaksional lintas-tenant (reset password dst.).
`params` memuat token reset hanya sementara — ditimpa `{}` setelah sent/dead (lihat
`app/core/email_outbox.py`). Status memakai text + CHECK (tanpa ENUM PostgreSQL).

Grants `app_runtime` (dilewati bila role belum ada: lokal/CI): SELECT, INSERT, UPDATE saja — tanpa
DELETE/TRUNCATE (pemangkasan baris lama oleh role owner). `infra/sql/app_runtime.sql` mencabut ulang
DELETE/TRUNCATE karena `GRANT ... ON ALL TABLES` di sana memberi DML penuh.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01 17:12:54.716694
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON email_outbox FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE ON email_outbox TO app_runtime;
  END IF;
END
$$
"""


def upgrade() -> None:
    op.create_table(
        "email_outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("template", sa.String(length=64), nullable=False),
        sa.Column("recipient", sa.String(length=254), nullable=False),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'sending', 'sent', 'failed', 'dead')",
            name=op.f("ck_email_outbox_status"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_email_outbox_attempts")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_outbox")),
    )
    op.create_index(
        "ix_email_outbox_status_next_attempt_at",
        "email_outbox",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    op.drop_index("ix_email_outbox_status_next_attempt_at", table_name="email_outbox")
    op.drop_table("email_outbox")
