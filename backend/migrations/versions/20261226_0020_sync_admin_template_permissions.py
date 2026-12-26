"""Samakan role Admin template tenant lama dengan template saat ini (ADR 0020 Keputusan PO 10)

Role template diisi saat provisioning (`install_role_templates`), jadi izin yang terdaftar sesudahnya
(approval, kurs, penomoran, notifikasi, recycle bin, paket, field kustom, ...) tidak dimiliki role
Admin tenant lama. Migrasi ini hanya MENAMBAHKAN izin template Admin yang belum dimiliki (tidak pernah
mencabut), per tenant dengan GUC `app.tenant_id` karena `iam_roles` ber-RLS FORCE (role owner Neon
bukan BYPASSRLS). `version` dinaikkan agar form edit role yang sedang terbuka mendapat 409, bukan
menimpa hasil sinkronisasi.

Daftar izin dibekukan di sini (bukan dibaca dari registry saat migrasi) agar deterministik; meta-test
memastikan daftar ⊆ ekspansi template Admin saat ini (tanpa `*.purge`). Izin yang terdaftar setelah
migrasi ini butuh migrasi sinkronisasi baru.

Downgrade tidak mencabut izin: tidak bisa dibedakan dari izin yang sudah dimiliki sebelumnya, dan
skema tidak berubah.

Revision ID: 0020
Revises: 0013
Create Date: 2026-12-26 17:00:00.000000
"""

import re
from collections.abc import Sequence

from alembic import op

revision: str = "0020"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Ekspansi template Admin (`*.*.*` tanpa `*.*.purge`) per 26 Des 2026.
ADMIN_PERMISSIONS: tuple[str, ...] = (
    "core.approval.approve",
    "core.approval.configure",
    "core.approval.view",
    "core.attachments.create",
    "core.attachments.view",
    "core.audit.view",
    "core.currency.configure",
    "core.currency.view",
    "core.fields.configure",
    "core.fields.view",
    "core.modules.configure",
    "core.modules.view",
    "core.notifications.edit",
    "core.notifications.view",
    "core.numbering.configure",
    "core.numbering.view",
    "core.plan.view",
    "core.recycle.restore",
    "core.recycle.view",
    "iam.member.configure",
    "iam.member.create",
    "iam.member.delete",
    "iam.member.edit",
    "iam.member.view",
    "iam.role.configure",
    "iam.role.create",
    "iam.role.delete",
    "iam.role.edit",
    "iam.role.view",
    "org.branch.configure",
    "org.branch.create",
    "org.branch.delete",
    "org.branch.edit",
    "org.branch.export",
    "org.branch.restore",
    "org.branch.view",
    "org.company.configure",
    "org.company.create",
    "org.company.delete",
    "org.company.edit",
    "org.company.export",
    "org.company.restore",
    "org.company.view",
    "org.warehouse.configure",
    "org.warehouse.create",
    "org.warehouse.delete",
    "org.warehouse.edit",
    "org.warehouse.export",
    "org.warehouse.restore",
    "org.warehouse.view",
)

_CODE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")


def sync_sql(codes: Sequence[str]) -> str:
    """SQL sinkronisasi (dipakai juga test di bawah role runtime ber-RLS)."""
    if not codes or not all(_CODE.fullmatch(c) for c in codes):
        raise ValueError("invalid permission codes")
    array = "ARRAY[" + ", ".join(f"'{c}'" for c in codes) + "]::text[]"
    return f"""
DO $$
DECLARE
  v_tenant uuid;
BEGIN
  FOR v_tenant IN SELECT id FROM tenants ORDER BY id LOOP
    PERFORM set_config('app.tenant_id', v_tenant::text, true);
    UPDATE iam_roles
       SET permissions = ARRAY(
             SELECT DISTINCT p FROM unnest(permissions || {array}) AS p ORDER BY p
           ),
           version = version + 1,
           updated_at = now()
     WHERE template_key = 'admin'
       AND deleted_at IS NULL
       AND NOT grants_all
       AND NOT (permissions @> {array});
  END LOOP;
  PERFORM set_config('app.tenant_id', '', true);
END
$$
"""  # noqa: S608 - kode izin divalidasi regex, bukan input pengguna


def upgrade() -> None:
    op.execute(sync_sql(ADMIN_PERMISSIONS))


def downgrade() -> None:
    # Sengaja tidak mencabut izin (lihat docstring); skema tidak berubah.
    pass
