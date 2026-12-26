"""Kuota hitungan paket (ADR 0020 §5): penambahan record tidak boleh melampaui batas paket.

`ensure_capacity(key)` membaca batas lewat port `Entitlements`, mengambil
`pg_advisory_xact_lock('plan-quota:<key>:<tenant>')` (juga untuk batas `None`, agar penambahan yang
sedang berjalan saat paket diturunkan tetap diserialkan), lalu, bila ada batas, menghitung pemakaian
dan menolak bila `current + adding > limit` → 409 `plan.limit_exceeded`. Pemanggil menulis di
transaksi yang sama, jadi dua request paralel tidak bisa sama-sama lolos.

Model ber-`__plan_quota__ = "<kunci>"` dicek otomatis di `TenantRepository.create` dan saat restore
Recycle Bin; hitungannya baris tenant yang belum dihapus (scope data pengguna diabaikan: batas
berlaku untuk seluruh tenant). Kursi `max_users` dicek eksplisit di layanan IAM.
"""

from collections.abc import Awaitable, Callable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.plans.service import EntitlementService
from app.core.ports.entitlements import Entitlements
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import PlanLimitExceeded
from app.framework.record import BaseRecord

QUOTA_ATTR = "__plan_quota__"
QUOTA_LOCK_TIMEOUT = "3s"  # sama dengan kunci IAM & penomoran; 55P03 → 409
# Isolasi transaksi + `lock_timeout` lokal transaksi bila pemanggil belum memasangnya.
_PRECHECK_SQL = sa.text(
    "SELECT current_setting('transaction_isolation') "
    "|| CASE WHEN current_setting('lock_timeout') = '0' "
    "THEN left(set_config('lock_timeout', :t, true), 0) ELSE '' END"
)


def quota_key(model: type) -> str | None:
    key: str | None = getattr(model, QUOTA_ATTR, None)
    return key


async def ensure_capacity(
    session: AsyncSession,
    key: str,
    *,
    count: Callable[[], Awaitable[int]],
    adding: int = 1,
    entitlements: Entitlements | None = None,
) -> None:
    limit = await (entitlements or EntitlementService(session)).limit(key)
    tenant_id = await ensure_tenant_bound(session)
    # COUNT sesudah kunci harus melihat commit transaksi lain: hanya benar di READ COMMITTED
    # (snapshot per statement). Isolasi lebih tinggi → tolak (fail closed), seperti kunci IAM.
    isolation = await session.scalar(_PRECHECK_SQL, {"t": QUOTA_LOCK_TIMEOUT})
    if isolation != "read committed":
        raise RuntimeError("plan quota checks require READ COMMITTED isolation")
    await session.execute(
        sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"plan-quota:{key}:{tenant_id}"},
    )
    if limit is None:
        return
    current = await count()
    if current + adding > limit:
        raise PlanLimitExceeded(key, limit=limit, current=current)


async def count_live(session: AsyncSession, model: type[BaseRecord]) -> int:
    """Baris tenant konteks yang belum dihapus (tanpa filter scope/company pengguna)."""
    tenant_id = await ensure_tenant_bound(session)
    stmt = sa.select(sa.func.count(model.id)).where(
        model.tenant_id == tenant_id, model.deleted_at.is_(None)
    )
    return int(await session.scalar(stmt) or 0)


async def ensure_record_capacity(session: AsyncSession, model: type[BaseRecord]) -> None:
    """Hook create/restore: no-op untuk model tanpa `__plan_quota__`."""
    key = quota_key(model)
    if key is not None:
        await ensure_capacity(session, key, count=lambda: count_live(session, model))
