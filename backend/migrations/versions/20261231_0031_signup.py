"""Pendaftaran mandiri (#26, CORE-ORG-01; ADR 0022)

- Tabel global `auth_signups`: satu tautan aktif per email (hash token saja), lalu jejak tenant yang
  dibuatnya dan pilihan industrinya.
- Fungsi `platform_create_tenant(name, slug)` (keputusan PO 30 Des 2026): satu-satunya cara role
  runtime membuat tenant. Selalu baris baru berstatus aktif; `tenants` sendiri tetap SELECT saja.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-31 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CREATE_TENANT_FN = """
CREATE FUNCTION platform_create_tenant(p_name text, p_slug text) RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
  v_id uuid;
BEGIN
  IF p_name IS NULL OR p_name <> btrim(p_name) OR p_name ~ '[[:cntrl:]]'
     OR length(p_name) NOT BETWEEN 1 AND 200 THEN
    RAISE EXCEPTION 'invalid tenant name' USING ERRCODE = 'check_violation';
  END IF;
  IF p_slug IS NULL OR p_slug !~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$' THEN
    RAISE EXCEPTION 'invalid tenant slug' USING ERRCODE = 'check_violation';
  END IF;
  -- UUIDv7: 48 bit milidetik, lalu versi 7 di atas UUIDv4 acak.
  v_id := encode(set_bit(set_bit(overlay(uuid_send(gen_random_uuid()) PLACING
    substring(int8send((extract(epoch FROM clock_timestamp()) * 1000)::bigint) FROM 3)
    FROM 1 FOR 6), 52, 1), 53, 1), 'hex')::uuid;
  INSERT INTO public.tenants (id, name, slug, status) VALUES (v_id, p_name, p_slug, 'active');
  RETURN v_id;
END
$fn$
"""

LOCK_DOWN_FUNCTION = "REVOKE ALL ON FUNCTION platform_create_tenant(text, text) FROM PUBLIC"

GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON auth_signups FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE, DELETE ON auth_signups TO app_runtime;
    GRANT EXECUTE ON FUNCTION platform_create_tenant(text, text) TO app_runtime;
  END IF;
END $$
"""


def upgrade() -> None:
    op.create_table(
        "auth_signups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("industry", sa.String(length=20), nullable=True),
        sa.Column("created_tenant_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "industry IS NULL OR industry IN ('trading', 'retail_fnb', 'services', 'manufacturing')",
            name=op.f("ck_auth_signups_industry"),
        ),
        sa.ForeignKeyConstraint(
            ["created_tenant_id"],
            ["tenants.id"],
            name=op.f("fk_auth_signups_created_tenant_id_tenants"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_signups")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_auth_signups_token_hash")),
    )
    op.create_index(
        "uq_auth_signups_pending_email",
        "auth_signups",
        ["email"],
        unique=True,
        postgresql_where=sa.text("used_at IS NULL"),
    )
    op.create_index(
        "ix_auth_signups_created_tenant_id",
        "auth_signups",
        ["created_tenant_id"],
        postgresql_where=sa.text("created_tenant_id IS NOT NULL"),
    )
    op.execute(CREATE_TENANT_FN)
    op.execute(LOCK_DOWN_FUNCTION)
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS platform_create_tenant(text, text)")
    op.drop_table("auth_signups")
