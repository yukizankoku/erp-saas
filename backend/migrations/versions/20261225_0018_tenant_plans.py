"""tenant_plans: penugasan paket per tenant + platform_start_trial + aksi audit plan_change (ADR 0020)

- `tenant_plans` = tabel GLOBAL (pola `tenants`, ADR 0004): tanpa RLS/BaseRecord. `app_runtime`
  (dilewati bila role belum ada): REVOKE ALL lalu SELECT saja. Tulis = role owner/platform.
  `infra/sql/app_runtime.sql` mencabut ulang hak tulis (idempoten).
- `platform_start_trial(uuid)`: SECURITY DEFINER milik owner, `search_path` dikunci, EXECUTE dicabut
  dari PUBLIC dan hanya diberikan ke `app_runtime`. Hanya menyisipkan baris `trial` (durasi tetap
  14 hari, katalog `trial.trial_days`) untuk tenant yang ada dan belum punya baris — tidak bisa
  memilih paket lain atau memperpanjang. Kembalian: true bila baris dibuat. Hanya untuk tenant
  konteks (`app.tenant_id` = argumen) berstatus `active`; selain itu `insufficient_privilege`.
- Backfill: semua tenant yang ada → `business`/`active` (Keputusan PO 2).
- CHECK `ck_audit_log_action` ditambah `plan_change`. Downgrade memasang CHECK lama `NOT VALID`
  (pola 0012): baris `plan_change` yang sudah ada tetap utuh (log append-only), baris baru dibatasi.

PERINGATAN: downgrade lalu upgrade membuang seluruh status trial/override (tabel di-drop) dan
backfill menjadikan SEMUA tenant `business/active`. Jangan dipakai di lingkungan berisi data paket
tanpa menyalin `tenant_plans` lebih dulu.

Kode paket & status disalin literal (migrasi beku); meta-test memastikan sama dengan katalog.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-25 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLAN_CODES = ("trial", "starter", "business", "enterprise")
STATUSES = ("trial", "active", "read_only", "archived", "purge_pending")
TRIAL_DAYS = 14

_AUDIT_BEFORE = (
    "create",
    "update",
    "delete",
    "restore",
    "purge",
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
_AUDIT_AFTER = (*_AUDIT_BEFORE, "plan_change")

START_TRIAL_FN = f"""
CREATE FUNCTION platform_start_trial(p_tenant_id uuid) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
  v_rows integer;
  v_status text;
BEGIN
  IF p_tenant_id IS NULL
     OR p_tenant_id IS DISTINCT FROM NULLIF(current_setting('app.tenant_id', true), '')::uuid THEN
    RAISE EXCEPTION 'tenant context mismatch' USING ERRCODE = 'insufficient_privilege';
  END IF;
  SELECT t.status INTO v_status FROM public.tenants t WHERE t.id = p_tenant_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'tenant does not exist' USING ERRCODE = 'foreign_key_violation';
  END IF;
  IF v_status <> 'active' THEN
    RAISE EXCEPTION 'tenant is not active' USING ERRCODE = 'insufficient_privilege';
  END IF;
  INSERT INTO public.tenant_plans (tenant_id, plan_code, status, trial_ends_at, updated_by)
  VALUES (p_tenant_id, 'trial', 'trial', now() + interval '{TRIAL_DAYS} days',
          'platform_start_trial')
  ON CONFLICT (tenant_id) DO NOTHING;
  GET DIAGNOSTICS v_rows = ROW_COUNT;
  RETURN v_rows = 1;
END
$fn$
"""  # noqa: S608 - konstanta modul, bukan input

LOCK_DOWN_FUNCTION = "REVOKE ALL ON FUNCTION platform_start_trial(uuid) FROM PUBLIC"

GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON tenant_plans FROM app_runtime;
    GRANT SELECT ON tenant_plans TO app_runtime;
    GRANT EXECUTE ON FUNCTION platform_start_trial(uuid) TO app_runtime;
  END IF;
END
$$
"""

BACKFILL_SQL = """
INSERT INTO tenant_plans (tenant_id, plan_code, status, updated_by)
SELECT id, 'business', 'active', 'migration:0018' FROM tenants
ON CONFLICT (tenant_id) DO NOTHING
"""


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "tenant_plans",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("plan_code", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "status_changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("purge_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "overrides",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("plan_code", PLAN_CODES), name=op.f("ck_tenant_plans_plan_code")),
        sa.CheckConstraint(_in("status", STATUSES), name=op.f("ck_tenant_plans_status")),
        sa.CheckConstraint(
            "jsonb_typeof(overrides) = 'object'", name=op.f("ck_tenant_plans_overrides_object")
        ),
        sa.CheckConstraint(
            "status <> 'trial' OR trial_ends_at IS NOT NULL",
            name=op.f("ck_tenant_plans_trial_has_end"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_tenant_plans_version_positive")),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_tenant_plans_tenant_id_tenants"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("tenant_id", name=op.f("pk_tenant_plans")),
    )
    op.execute(START_TRIAL_FN)
    op.execute(LOCK_DOWN_FUNCTION)
    op.execute(GRANTS_SQL)
    op.execute(BACKFILL_SQL)

    op.drop_constraint(op.f("ck_audit_log_action"), "audit_log", type_="check")
    op.create_check_constraint(
        op.f("ck_audit_log_action"), "audit_log", _in("action", _AUDIT_AFTER)
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_audit_log_action"), "audit_log", type_="check")
    op.execute(
        "ALTER TABLE audit_log ADD CONSTRAINT ck_audit_log_action "
        f"CHECK ({_in('action', _AUDIT_BEFORE)}) NOT VALID"
    )
    op.execute("DROP FUNCTION IF EXISTS platform_start_trial(uuid)")
    op.drop_table("tenant_plans")
