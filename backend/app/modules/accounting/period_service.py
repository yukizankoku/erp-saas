"""Periode akuntansi: tutup dan buka bulan per perusahaan (ACC-04, ADR 0023 §4)."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.business_date import business_date
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import PeriodLocked, RecordFieldInvalid, VersionConflict
from app.framework.repository import TenantRepository
from app.modules.accounting.locks import company_lock
from app.modules.accounting.models import PeriodLock
from app.modules.org.services import CompanyService

LOCK = "periods"


@dataclass(frozen=True, slots=True)
class Periods:
    locked_until: date | None
    closable_until: date  # akhir bulan terakhir yang sudah lewat, menurut zona waktu perusahaan
    fiscal_year_start_month: int


class PeriodLockRepository(TenantRepository[PeriodLock]):
    model = PeriodLock


def _is_month_end(day: date) -> bool:
    return day.day == monthrange(day.year, day.month)[1]


async def ensure_period_open(session: AsyncSession, company_id: UUID, on: date) -> None:
    """WAJIB dipanggil dalam transaksi yang memposting jurnal bertanggal `on`, sebelum menulis.

    Kuncinya berbagi: posting lain tidak saling menunggu, tetapi penutupan periode menunggu semua
    posting yang sudah lolos di sini, jadi tidak ada jurnal yang menyusul ke periode tertutup.
    Tidak memakai scope pengguna: kunci yang tidak terlihat akan terbaca sebagai periode terbuka.
    """
    await company_lock(session, LOCK, company_id, shared=True)
    lock = await _current(session, company_id)
    if lock is not None and lock.locked_until is not None and on <= lock.locked_until:
        raise PeriodLocked(lock.locked_until)


async def _current(session: AsyncSession, company_id: UUID) -> PeriodLock | None:
    tenant_id = await ensure_tenant_bound(session)
    stmt = sa.select(PeriodLock).where(
        PeriodLock.tenant_id == tenant_id,
        PeriodLock.company_id == company_id,
        PeriodLock.deleted_at.is_(None),
    )
    rows = await session.scalars(stmt.execution_options(populate_existing=True))
    return rows.one_or_none()


class PeriodService:
    """Menutup selalu sampai akhir bulan dan mencakup semua bulan sebelumnya. Mengubah kunci butuh
    akses ke seluruh perusahaan, bukan satu cabang. `expected` = kunci yang dilihat pengguna:
    bila sudah diubah orang lain, permintaannya ditolak (409) alih-alih menimpa."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.records = PeriodLockRepository(session)
        self.companies = CompanyService(session)

    async def get(self, company_id: UUID, *, now: datetime | None = None) -> Periods:
        company = await self.companies.get(company_id)  # 404 di luar cakupan
        lock = await _current(self.session, company_id)
        today = business_date(now or datetime.now(UTC), company.timezone)
        return Periods(
            locked_until=lock.locked_until if lock else None,
            closable_until=today.replace(day=1) - timedelta(days=1),
            fiscal_year_start_month=company.fiscal_year_start_month,
        )

    async def close(
        self, company_id: UUID, until: date, *, expected: date | None, now: datetime | None = None
    ) -> Periods:
        lock = await self._begin(company_id, expected)
        if not _is_month_end(until):
            raise RecordFieldInvalid("until", "accounting.month_end_required")
        if until > (await self.get(company_id, now=now)).closable_until:
            raise RecordFieldInvalid("until", "accounting.period_not_ended")
        if expected is not None and until <= expected:
            raise RecordFieldInvalid("until", "accounting.period_already_closed")
        await self._save(company_id, lock, until, reason=None)
        return await self.get(company_id, now=now)

    async def reopen(
        self, company_id: UUID, until: date | None, *, expected: date | None, reason: str
    ) -> Periods:
        """`until` = kunci yang tersisa; `None` membuka semuanya."""
        lock = await self._begin(company_id, expected)
        if until is not None and not _is_month_end(until):
            raise RecordFieldInvalid("until", "accounting.month_end_required")
        if expected is None or (until is not None and until >= expected):
            raise RecordFieldInvalid("until", "accounting.period_not_closed")
        await self._save(company_id, lock, until, reason=reason)
        return await self.get(company_id)

    async def _begin(self, company_id: UUID, expected: date | None) -> PeriodLock | None:
        await self.companies.require_full_company(company_id)
        await company_lock(self.session, LOCK, company_id)
        lock = await _current(self.session, company_id)
        if (lock.locked_until if lock else None) != expected:
            raise VersionConflict()
        return lock

    async def _save(
        self, company_id: UUID, lock: PeriodLock | None, until: date | None, reason: str | None
    ) -> None:
        values: dict[str, Any] = {"locked_until": until, "reason": reason}
        if lock is None:
            await self.records.create(values | {"company_id": company_id})
        else:
            await self.records.update(lock.id, values, expected_version=lock.version)
