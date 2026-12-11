"""Keanggotaan tenant untuk modul auth: cek member aktif & penemuan tenant (ADR 0008 §4, #3B).

Implementasi `app.modules.auth.ports.TenantAccessPort`.

`is_active_member` berjalan di `tenant_context` + `ensure_tenant_bound` (pola `require_permission`):
RLS `tenant_isolation` tetap berlaku, tanpa bypass.

`list_user_tenants` adalah SATU-SATUNYA tempat GUC `app.self_user_id` di-set (transaction-local,
dari `principal.user_id`), lalu membaca `iam_memberships` JOIN `tenants` lewat SQL eksplisit dan
mengakhiri transaksi. Policy `self_membership_select` (migrasi 0008) hanya membuka baris milik user
itu sendiri. Larangan string `app.self_user_id` di tempat lain dijaga `check_orm_banned_apis.py`.
"""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import tenant_context
from app.core.tenancy.session import ensure_tenant_bound
from app.modules.auth.ports import TenantSummary
from app.modules.auth.services import Principal

_MEMBER_SQL = text(
    """
    SELECT 1
    FROM iam_memberships m
    JOIN tenants t ON t.id = m.tenant_id AND t.status = 'active'
    WHERE m.tenant_id = :tenant_id AND m.user_id = :user_id
      AND m.status = 'active' AND m.deleted_at IS NULL
    """
)
_SET_SELF_USER = text("SELECT set_config('app.self_user_id', :uid, true)")
_USER_TENANTS_SQL = text(
    """
    SELECT t.id AS tenant_id, t.name AS name
    FROM iam_memberships m
    JOIN tenants t ON t.id = m.tenant_id AND t.status = 'active'
    WHERE m.user_id = :user_id AND m.status = 'active' AND m.deleted_at IS NULL
    ORDER BY t.name, t.id
    """
)


async def list_user_tenants(session: AsyncSession, principal: Principal) -> list[TenantSummary]:
    """Tenant aktif milik user pada `principal`. Mengakhiri transaksi sesi (GUC ikut hilang)."""
    try:
        await session.execute(_SET_SELF_USER, {"uid": str(principal.user_id)})
        rows = (await session.execute(_USER_TENANTS_SQL, {"user_id": principal.user_id})).all()
        return [TenantSummary(tenant_id=r.tenant_id, name=r.name) for r in rows]
    finally:
        await session.rollback()  # akhir transaksi: nilai GUC lokal tidak bertahan


class IamTenantAccess:
    async def is_active_member(
        self, session: AsyncSession, *, user_id: UUID, tenant_id: UUID
    ) -> bool:
        with tenant_context(tenant_id, user_id=user_id):
            await ensure_tenant_bound(session)
            found = await session.execute(_MEMBER_SQL, {"tenant_id": tenant_id, "user_id": user_id})
        return found.first() is not None

    async def list_tenants(
        self, session: AsyncSession, principal: Principal
    ) -> list[TenantSummary]:
        return await list_user_tenants(session, principal)
