"""Tambahkan izin impor org ke role Admin template tenant lama (CORE-IMX-04, ADR 0015 bagian B2)

Lanjutan 0020 (Keputusan PO 10 di ADR 0020: role Admin disamakan dengan template) untuk izin yang
baru terdaftar: `org.<company|branch|warehouse>.import`. Aturannya sama: hanya MENAMBAH, per tenant
dengan GUC `app.tenant_id` (RLS FORCE), `version` naik, dan setiap role yang berubah dicatat di
`security_events` (`details.source = migration:0022`). Izin impor tidak memberi hak tulis baru:
setiap baris tetap butuh `create`/`edit` daftar itu.

Mode offline (`--sql`) melewati sinkronisasi karena butuh membaca data. Downgrade tidak mencabut
izin: tidak bisa dibedakan dari yang diberikan tenant sendiri, dan skema tidak berubah.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-28 18:30:00.000000
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Connection

from app.core.ids import uuid7

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADMIN_PERMISSIONS: tuple[str, ...] = (
    "org.branch.import",
    "org.company.import",
    "org.warehouse.import",
)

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


def sync(connection: Connection) -> int:
    """Kembalikan jumlah role yang berubah."""
    wanted = list(ADMIN_PERMISSIONS)
    tenants = connection.execute(sa.text("SELECT id FROM tenants ORDER BY id")).scalars().all()
    changed = 0
    for tenant_id in tenants:
        connection.execute(_SET_TENANT, {"t": str(tenant_id)})
        rows = connection.execute(_MISSING, {"t": tenant_id, "c": wanted}).all()
        for role_id, permissions in rows:
            merged = sorted({*permissions, *wanted})
            connection.execute(_UPDATE, {"p": merged, "i": role_id})
            details = {
                "tenant_id": str(tenant_id),
                "role_id": str(role_id),
                "added": sorted(set(wanted) - set(permissions)),
                "removed": [],
                "source": "migration:0022",
            }
            connection.execute(_EVENT, {"id": uuid7(), "d": json.dumps(details)})
            changed += 1
    connection.execute(_SET_TENANT, {"t": ""})
    return changed


def upgrade() -> None:
    if op.get_context().as_sql:
        return
    sync(op.get_bind())


def downgrade() -> None:
    # Sengaja tidak mencabut izin (lihat docstring); skema tidak berubah.
    pass
