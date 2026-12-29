"""Beri izin baru ke role Admin template tenant lama, dari migrasi (Keputusan PO 10, ADR 0020).

Hanya MENAMBAH, per tenant dengan GUC `app.tenant_id` (RLS FORCE); `version` naik dan setiap role
yang berubah dicatat di `security_events`. Bentuknya sama dengan migrasi 0022.
"""

import json
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy import Connection

from app.core.ids import uuid7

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


def grant_to_admin_roles(connection: Connection, permissions: Iterable[str], *, source: str) -> int:
    """Kembalikan jumlah role yang berubah. Izin `purge` ditolak: Admin tidak memilikinya."""
    wanted = sorted(set(permissions))
    if any(code.endswith(".purge") for code in wanted):
        raise ValueError("purge permissions are never granted to Admin")
    tenants = connection.execute(sa.text("SELECT id FROM tenants ORDER BY id")).scalars().all()
    changed = 0
    for tenant_id in tenants:
        connection.execute(_SET_TENANT, {"t": str(tenant_id)})
        for role_id, current in connection.execute(_MISSING, {"t": tenant_id, "c": wanted}).all():
            connection.execute(_UPDATE, {"p": sorted({*current, *wanted}), "i": role_id})
            details = {
                "tenant_id": str(tenant_id),
                "role_id": str(role_id),
                "added": sorted(set(wanted) - set(current)),
                "removed": [],
                "source": source,
            }
            connection.execute(_EVENT, {"id": uuid7(), "d": json.dumps(details)})
            changed += 1
    connection.execute(_SET_TENANT, {"t": ""})
    return changed
