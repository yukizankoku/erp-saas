"""Durasi trial 30 hari (ADR 0020 Keputusan PO 11, 26 Des 2026)

`platform_start_trial` diganti dengan `CREATE OR REPLACE` (owner, `SECURITY DEFINER`, `search_path`
terkunci dan hak EXECUTE tetap: REVOKE dari PUBLIC, GRANT ke `app_runtime` dari migrasi 0018). Badan
fungsi identik dengan 0018 kecuali durasinya; test unit memastikan `start_trial_fn(14)` sama persis
dengan fungsi 0018 sehingga downgrade mengembalikan fungsi aslinya.

Baris trial yang sudah ada tidak diubah: produksi belum punya baris trial (backfill 0018 = business),
dan trial yang sedang berjalan di lingkungan dev tetap pada tanggal berakhirnya.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-26 18:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TRIAL_DAYS = 30
PREVIOUS_TRIAL_DAYS = 14


def start_trial_fn(days: int) -> str:
    """`platform_start_trial` dengan durasi `days` (badan sama dengan migrasi 0018)."""
    if not isinstance(days, int) or isinstance(days, bool) or not 0 < days <= 366:
        raise ValueError("invalid trial duration")
    return f"""
CREATE OR REPLACE FUNCTION platform_start_trial(p_tenant_id uuid) RETURNS boolean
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
  VALUES (p_tenant_id, 'trial', 'trial', now() + interval '{days} days',
          'platform_start_trial')
  ON CONFLICT (tenant_id) DO NOTHING;
  GET DIAGNOSTICS v_rows = ROW_COUNT;
  RETURN v_rows = 1;
END
$fn$
"""  # noqa: S608 - durasi integer tervalidasi, bukan input


def upgrade() -> None:
    op.execute(start_trial_fn(TRIAL_DAYS))


def downgrade() -> None:
    op.execute(start_trial_fn(PREVIOUS_TRIAL_DAYS))
