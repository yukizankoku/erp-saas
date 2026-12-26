"""Samakan role Admin template tenant lama dengan template saat ini (ADR 0020 Keputusan PO 10)

Role template diisi saat provisioning (`install_role_templates`), jadi izin yang terdaftar sesudahnya
(approval, kurs, penomoran, notifikasi, recycle bin, paket, field kustom, ...) tidak dimiliki role
Admin tenant lama. Migrasi ini hanya MENAMBAHKAN izin template Admin yang belum dimiliki (tidak pernah
mencabut), per tenant dengan GUC `app.tenant_id` karena `iam_roles` ber-RLS FORCE (role owner Neon
bukan BYPASSRLS). `version` dinaikkan agar form edit role yang sedang terbuka mendapat 409, bukan
menimpa hasil sinkronisasi. Setiap role yang berubah dicatat di `security_events`
(`iam.role.permissions_changed`, `user_id` NULL, `details.source = migration:0020`, ADR 0008 §9).

Daftar izin dibekukan di sini (bukan dibaca dari registry saat migrasi) agar deterministik; meta-test
memastikan daftar ⊆ ekspansi template Admin saat ini (tanpa `*.purge`). Izin yang terdaftar setelah
migrasi ini butuh migrasi sinkronisasi baru.

Mode offline (`alembic upgrade --sql`) melewati sinkronisasi karena butuh membaca data; jalankan
online (workflow `db-migrate` menjalankan online).

Downgrade tidak mencabut izin: tidak bisa dibedakan dari izin yang sudah dimiliki sebelumnya, dan
skema tidak berubah.

Revision ID: 0020
Revises: 0013
Create Date: 2026-12-26 17:00:00.000000
"""

import json
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Connection

from app.core.ids import uuid7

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
_SET_TENANT = sa.text("SELECT set_config('app.tenant_id', :t, true)")
_MISSING = sa.text(
    "SELECT id, permissions FROM iam_roles WHERE tenant_id = :t AND template_key = 'admin' "
    "AND deleted_at IS NULL AND NOT grants_all AND NOT (permissions @> CAST(:c AS text[])) "
    "ORDER BY id FOR UPDATE"
)
_UPDATE = sa.text(
    "UPDATE iam_roles SET permissions = CAST(:p AS text[]), version = version + 1, "
    "updated_at = now() WHERE id = :i"
)
_EVENT = sa.text(
    "INSERT INTO security_events (id, event_type, user_id, details) "
    "VALUES (:id, 'iam.role.permissions_changed', NULL, CAST(:d AS jsonb))"
)


def sync(connection: Connection, codes: Sequence[str]) -> int:
    """Tambahkan `codes` yang belum dimiliki role Admin template di setiap tenant.

    Per tenant: GUC `app.tenant_id` (RLS FORCE), kunci baris, perbarui, catat event. Mengembalikan
    jumlah role yang berubah. Dipakai juga test di bawah role tanpa BYPASSRLS.
    """
    if not codes or not all(_CODE.fullmatch(c) for c in codes):
        raise ValueError("invalid permission codes")
    wanted = sorted(set(codes))
    tenants = connection.execute(sa.text("SELECT id FROM tenants ORDER BY id")).scalars().all()
    changed = 0
    for tenant_id in tenants:
        connection.execute(_SET_TENANT, {"t": str(tenant_id)})
        for role_id, permissions in connection.execute(
            _MISSING, {"t": tenant_id, "c": wanted}
        ).all():
            added = sorted(set(wanted) - set(permissions))
            merged = sorted(set(permissions) | set(wanted))
            connection.execute(_UPDATE, {"p": merged, "i": role_id})
            details = {
                "tenant_id": str(tenant_id),
                "role_id": str(role_id),
                "added": added,
                "removed": [],
                "source": "migration:0020",
            }
            connection.execute(_EVENT, {"id": uuid7(), "d": json.dumps(details)})
            changed += 1
    connection.execute(_SET_TENANT, {"t": ""})
    return changed


def upgrade() -> None:
    if op.get_context().as_sql:  # mode offline (--sql) tak bisa membaca data: jalankan online
        return
    sync(op.get_bind(), ADMIN_PERMISSIONS)


def downgrade() -> None:
    # Sengaja tidak mencabut izin (lihat docstring); skema tidak berubah.
    pass
