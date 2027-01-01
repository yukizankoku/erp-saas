"""Kunci per perusahaan untuk aturan akuntansi yang melibatkan banyak baris (ADR 0023 §4)."""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.plan_quota import prepare_quota_lock

# Susunan akun, peran akun, dan posting jurnal (berbagi).
ACCOUNTS = "accounts"


async def company_lock(
    session: AsyncSession, name: str, company_id: UUID, *, shared: bool = False
) -> None:
    """Dipegang sampai transaksi selesai. Pemegang `shared` tidak saling menunggu, hanya menunggu
    (dan ditunggu) pemegang eksklusif. Tunggu dibatasi 3 detik (409)."""
    tenant_id = await ensure_tenant_bound(session)
    await prepare_quota_lock(session, f"accounting {name}")
    key = sa.func.hashtextextended(f"accounting.{name}:{tenant_id}:{company_id}", 0)
    lock = sa.func.pg_advisory_xact_lock_shared if shared else sa.func.pg_advisory_xact_lock
    await session.execute(sa.select(lock(key)))
