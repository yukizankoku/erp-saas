"""Layanan penomoran: CRUD seri + `next_number` transaksional (CORE-SEQ-01/02, ADR 0011).

Service tidak commit: nomor ikut transaksi pemanggil (rollback mengembalikan nomor). Setelah
error dari service, sesi wajib di-rollback oleh pemanggil.
"""

from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordNotFound
from app.framework.repository import UNIQUE_VIOLATION, Page, TenantRepository
from app.modules.numbering.errors import (
    InvalidPattern,
    NumberingContextInvalid,
    ResetPeriodLocked,
    SeriesExists,
    SeriesUnavailable,
)
from app.modules.numbering.models import NumberSeries, NumberSeriesCounter
from app.modules.numbering.pattern import parse_pattern, period_key, render
from app.modules.numbering.schemas import SeriesCreate, SeriesUpdate
from app.modules.org.services import BranchService, CompanyService


def _is_unique_violation(exc: IntegrityError) -> bool:
    return getattr(exc.orig, "sqlstate", None) == UNIQUE_VIOLATION


class SeriesRepository(TenantRepository[NumberSeries]):
    model = NumberSeries

    async def resolve(
        self, company_id: UUID, doc_type: str, branch_id: UUID | None, device_id: str | None
    ) -> NumberSeries | None:
        """Seri aktif paling spesifik: device cocok > cabang cocok > seri company/umum."""
        await ensure_tenant_bound(self.session)
        m = self.model
        branch_match: sa.ColumnElement[bool] = m.branch_id.is_(None)
        if branch_id is not None:
            branch_match = sa.or_(branch_match, m.branch_id == branch_id)
        device_match: sa.ColumnElement[bool] = m.device_id.is_(None)
        if device_id is not None:
            device_match = sa.or_(device_match, m.device_id == device_id)
        stmt = (
            self.select()
            .where(
                m.company_id == company_id,
                m.doc_type == doc_type,
                m.active.is_(True),
                branch_match,
                device_match,
            )
            .order_by(m.device_id.is_(None), m.branch_id.is_(None))
            .limit(1)
        )
        return (await self.session.scalars(stmt)).first()

    async def has_counters(self, series_id: UUID) -> bool:
        await ensure_tenant_bound(self.session)
        c = NumberSeriesCounter
        stmt = sa.select(c.id).where(c.series_id == series_id, c.deleted_at.is_(None)).limit(1)
        return (await self.session.scalars(stmt)).first() is not None


class NumberingService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.series = SeriesRepository(session)

    # --- CRUD seri (audit otomatis; permission `core.numbering.configure` di controller) ---

    async def get_series(self, series_id: UUID) -> NumberSeries:
        series = await self.series.get(series_id)
        if series is None:
            raise RecordNotFound()
        return series

    async def list_series(self, *, page: int = 1, page_size: int = 50) -> Page[NumberSeries]:
        return await self.series.list(page=page, page_size=page_size)

    async def create_series(self, data: SeriesCreate) -> NumberSeries:
        try:
            return await self.series.create(data.model_dump())
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise SeriesExists() from exc
            raise

    async def update_series(
        self, series_id: UUID, data: SeriesUpdate, *, expected_version: int
    ) -> NumberSeries:
        current = await self.get_series(series_id)
        values = data.model_dump(exclude_unset=True)
        reset = values.get("reset_period", current.reset_period)
        parse_pattern(values.get("pattern", current.pattern), reset)  # pola ⇄ reset konsisten
        if reset != current.reset_period and await self.series.has_counters(series_id):
            raise ResetPeriodLocked()
        return await self.series.update(series_id, values, expected_version=expected_version)

    async def deactivate_series(self, series_id: UUID, *, expected_version: int) -> NumberSeries:
        return await self.series.update(
            series_id, {"active": False}, expected_version=expected_version
        )

    # --- Penerbitan nomor ---

    async def next_number(
        self,
        doc_type: str,
        company_id: UUID,
        branch_id: UUID | None = None,
        device_id: str | None = None,
        at: datetime | None = None,
    ) -> str:
        """Nomor berikutnya; dipanggil di transaksi yang sama dengan penyimpanan dokumen."""
        at = at or datetime.now(UTC)
        if at.tzinfo is None:
            raise ValueError("`at` must be timezone-aware")
        await ensure_tenant_bound(self.session)
        company = await CompanyService(self.session).get(company_id)
        branch = None
        if branch_id is not None:
            branch = await BranchService(self.session).get(branch_id)
            if branch.company_id != company_id:
                raise NumberingContextInvalid()
        series = await self.series.resolve(company_id, doc_type, branch_id, device_id)
        if series is None:
            raise SeriesUnavailable()
        try:
            parsed = parse_pattern(series.pattern, series.reset_period)
        except InvalidPattern as exc:  # data rusak/di-edit manual
            raise NumberingContextInvalid() from exc
        if "BRANCH" in parsed.tokens and branch is None:
            raise NumberingContextInvalid()
        # Periode & tanggal dalam zona cabang (bila diisi) lalu company (PRD §6.7: simpan UTC).
        local = at.astimezone(ZoneInfo((branch.timezone if branch else None) or company.timezone))
        seq = await self._take(series.id, period_key(series.reset_period, local))
        return render(
            parsed,
            seq=seq,
            local=local,
            branch=branch.code if branch else "",
            company=company.code,
        )

    async def _lock_counter(self, series_id: UUID, key: str) -> NumberSeriesCounter | None:
        c = NumberSeriesCounter
        stmt = (
            sa.select(c)
            .where(
                c.tenant_id == (await ensure_tenant_bound(self.session)),
                c.series_id == series_id,
                c.period_key == key,
                c.deleted_at.is_(None),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(stmt)).first()

    async def _take(self, series_id: UUID, key: str) -> int:
        """Ambil & naikkan counter di bawah row lock; baris periode baru dibuat race-safe.

        Dua transaksi yang sama-sama membuat counter periode baru: yang kedua menunggu di unique
        index sampai yang pertama commit (lalu unique violation → ambil baris itu dengan lock)
        atau rollback (lalu insert-nya sendiri berhasil). Tidak ada nomor ganda maupun lubang.
        """
        counter = await self._lock_counter(series_id, key)
        if counter is None:
            try:
                async with self.session.begin_nested():  # savepoint: hanya insert ini yang batal
                    fresh = NumberSeriesCounter()
                    fresh.tenant_id = await ensure_tenant_bound(self.session)
                    fresh.series_id = series_id
                    fresh.period_key = key
                    fresh.next_value = 2
                    self.session.add(fresh)
                    await self.session.flush()
                return 1
            except IntegrityError as exc:
                if not _is_unique_violation(exc):
                    raise
                counter = await self._lock_counter(series_id, key)
                if counter is None:  # tak mungkin: counter tak pernah dihapus
                    raise RuntimeError("number counter vanished after unique violation") from exc
        value = counter.next_value
        counter.next_value = value + 1
        await self.session.flush()
        return value
