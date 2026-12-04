"""mfa_totp: faktor TOTP, kode pemulihan, tantangan login MFA (CORE-IAM-02, P1-04; ADR 0007)

Tabel GLOBAL (tanpa tenant_id/RLS; ADR 0006 §1). Perubahan:
- `users.mfa_required` (kebijakan, default false); `auth_sessions.mfa_verified` (default false).
- CHECK `revoked_reason` ditambah nilai `mfa_changed`.
- Tabel baru `user_mfa` (secret TOTP terenkripsi di aplikasi), `mfa_recovery_codes` (hash saja),
  `mfa_challenges` (token login MFA, hash saja).

Grants `app_runtime` (dilewati bila role belum ada): SELECT, INSERT, UPDATE saja — tanpa DELETE/TRUNCATE
(kode pemulihan yang dipakai/dibatalkan hanya diberi `used_at`). `infra/sql/app_runtime.sql` mencabut
ulang DELETE/TRUNCATE karena `GRANT ... ON ALL TABLES` di sana memberi DML penuh.

Revision ID: 0005
Revises: 0007 (semula 0004; disambung setelah 0007 lampiran merged lebih dulu ke develop)
Create Date: 2026-12-02 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON user_mfa, mfa_recovery_codes, mfa_challenges FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE ON user_mfa, mfa_recovery_codes, mfa_challenges TO app_runtime;
  END IF;
END
$$
"""

_OLD_REASONS = "('logout', 'revoked', 'token_reuse', 'password_reset', 'user_disabled')"
_NEW_REASONS = (
    "('logout', 'revoked', 'token_reuse', 'password_reset', 'user_disabled', 'mfa_changed')"
)
_CK = "ck_auth_sessions_revoked_reason"


def _now() -> sa.TextClause:
    return sa.text("now()")


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("mfa_required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "auth_sessions",
        sa.Column("mfa_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.drop_constraint(op.f(_CK), "auth_sessions", type_="check")
    op.create_check_constraint(
        op.f(_CK), "auth_sessions", f"revoked_reason IS NULL OR revoked_reason IN {_NEW_REASONS}"
    )

    op.create_table(
        "user_mfa",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("secret_enc", sa.LargeBinary(), nullable=True),
        sa.Column("pending_secret_enc", sa.LargeBinary(), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_step", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_mfa_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_user_mfa")),
    )
    op.create_table(
        "mfa_recovery_codes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_mfa_recovery_codes_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mfa_recovery_codes")),
        sa.UniqueConstraint(
            "user_id", "code_hash", name=op.f("uq_mfa_recovery_codes_user_id_code_hash")
        ),
    )
    op.create_index(
        op.f("ix_mfa_recovery_codes_user_id"), "mfa_recovery_codes", ["user_id"], unique=False
    )
    op.create_table(
        "mfa_challenges",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("client", sa.String(length=10), server_default=sa.text("'web'"), nullable=False),
        sa.Column("ip_address", sa.String(length=45), nullable=True),
        sa.Column(
            "user_agent", sa.String(length=500), server_default=sa.text("''"), nullable=False
        ),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_mfa_challenges_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mfa_challenges")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_mfa_challenges_token_hash")),
    )
    op.create_index(op.f("ix_mfa_challenges_user_id"), "mfa_challenges", ["user_id"], unique=False)
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    # Downgrade membuang secret TOTP: user ber-MFA diam-diam kehilangan faktor keduanya. Tolak.
    enabled = (
        op.get_bind()
        .execute(sa.text("SELECT count(*) FROM user_mfa WHERE enabled_at IS NOT NULL"))
        .scalar_one()
    )
    if enabled:
        raise RuntimeError(
            f"refusing to downgrade 0005: {enabled} user(s) have MFA enabled; "
            "disable their MFA first (downgrade would silently remove their second factor)"
        )
    op.drop_index(op.f("ix_mfa_challenges_user_id"), table_name="mfa_challenges")
    op.drop_table("mfa_challenges")
    op.drop_index(op.f("ix_mfa_recovery_codes_user_id"), table_name="mfa_recovery_codes")
    op.drop_table("mfa_recovery_codes")
    op.drop_table("user_mfa")
    # Sesi yang dicabut karena perubahan MFA dikembalikan ke alasan generik sebelum CHECK lama dipasang.
    op.execute(
        "UPDATE auth_sessions SET revoked_reason = 'revoked' WHERE revoked_reason = 'mfa_changed'"
    )
    op.drop_constraint(op.f(_CK), "auth_sessions", type_="check")
    op.create_check_constraint(
        op.f(_CK), "auth_sessions", f"revoked_reason IS NULL OR revoked_reason IN {_OLD_REASONS}"
    )
    op.drop_column("auth_sessions", "mfa_verified")
    op.drop_column("users", "mfa_required")
