"""Layanan penomoran: CRUD seri + `next_number` transaksional (CORE-SEQ-01/02, ADR 0011).

Service tidak commit: nomor ikut transaksi pemanggil (rollback mengembalikan nomor). Setelah
error dari service, sesi wajib di-rollback oleh pemanggil.
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordNotFound, RecordReferenceInvalid
from app.framework.repository import UNIQUE_VIOLATION, Page, TenantRepository
from app.modules.numbering.errors import (
    InvalidPattern,
    NumberingContextInvalid,
    PatternReused,
    ResetPeriodLocked,
    SeriesBusy,
    SeriesExhausted,
    SeriesExists,
    SeriesUnavailable,
)
from app.modules.numbering.models import NumberSeries, NumberSeriesCounter
from app.modules.numbering.pattern import (
    ParsedPattern,
    parse_pattern,
    patterns_overlap,
    period_key,
    render,
    validate_codes,
    validate_doc_type,
)
from app.modules.numbering.schemas import SeriesCreate, SeriesUpdate
from app.modules.org.models import Branch, Company
from app.modules.org.services import BranchService, CompanyService

logger = logging.getLogger(__name__)


def _is_unique_violation(exc: IntegrityError) -> bool:
    return getattr(exc.orig, "sqlstate", None) == UNIQUE_VIOLATION


COUNTER_PERIOD_INDEX = "uq_number_series_counters_tenant_id_series_id_period_key"
SCOPE_INDEX = "uq_number_series_scope"
LOCK_NOT_AVAILABLE = "55P03"
CONFIG_LOCK_TIMEOUT_MS = 3000  # hanya tulis konfigurasi seri; `next_number` tetap menunggu
SKIP_BATCH = 500  # nomor per query saat melewati kode yang sudah dipakai
SKIP_LIMIT = 50_000

# Kode → mana yang sudah dipakai record aktif.
Taken = Callable[[Collection[str]], Awaitable[set[str]]]


def _violates(exc: IntegrityError, index: str) -> bool:
    """23505 pada unique index `index` saja; pelanggaran lain harus di-raise ulang."""
    if not _is_unique_violation(exc):
        return False
    orig = exc.orig
    driver = getattr(orig, "driver_exception", None) or getattr(orig, "__cause__", None)
    name = getattr(driver, "constraint_name", None) or getattr(
        getattr(orig, "diag", None), "constraint_name", None
    )
    return bool(name == index)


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
        # Sengaja tanpa scope data (bukan `self.select()`): pemanggil ber-scope cabang tetap harus
        # bisa menerbitkan nomor dari seri company. Company/cabang sudah dicek oleh `next_number`.
        stmt = (
            sa.select(m)
            .where(
                m.tenant_id == require_tenant_id(),
                m.deleted_at.is_(None),
                m.company_id == company_id,
                m.doc_type == doc_type,
                m.active.is_(True),
                branch_match,
                device_match,
            )
            .order_by(m.device_id.is_(None), m.branch_id.is_(None))
            .limit(1)
            # FOR SHARE: berkonflik dengan FOR UPDATE di `update_series` (ADR 0011 §5) sehingga
            # `reset_period` tak bisa berubah bersamaan dengan penerbitan nomor pertama.
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(stmt)).first()

    async def search(
        self, filters: dict[str, object], *, page: int, page_size: int
    ) -> Page[NumberSeries]:
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(*(getattr(self.model, name) == value for name, value in filters.items()))
            .order_by(self.model.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size + 1)
        )
        rows = (await self.session.scalars(stmt)).all()
        return Page(rows[:page_size], page, page_size, has_more=len(rows) > page_size)

    async def lock_scope(
        self, company_id: UUID, branch_id: UUID | None, doc_type: str, device_id: str | None
    ) -> Sequence[NumberSeries]:
        """Kunci FOR UPDATE semua seri (aktif/nonaktif) satu scope, urut id agar tak deadlock.

        Advisory lock lebih dulu: scope yang masih kosong tak punya baris untuk dikunci.
        """
        tenant_id = await ensure_tenant_bound(self.session)
        key = f"number-series:{tenant_id}:{company_id}:{branch_id}:{doc_type}:{device_id}"
        await self.session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key}
        )
        m = self.model
        stmt = (
            self.select()
            .where(
                m.company_id == company_id,
                m.branch_id.is_not_distinct_from(branch_id),
                m.doc_type == doc_type,
                m.device_id.is_not_distinct_from(device_id),
            )
            .order_by(m.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(stmt)).all()

    async def has_counters(self, *series_ids: UUID) -> bool:
        # Counter bukan lewat `self.select()` (model lain): kriteria tenant eksplisit di bawah +
        # filter ORM + RLS; tak punya scope company/cabang (ADR 0004 §7).
        await ensure_tenant_bound(self.session)
        c = NumberSeriesCounter
        stmt = (
            sa.select(c.id)
            .where(
                c.tenant_id == require_tenant_id(),
                c.series_id.in_(series_ids),
                c.deleted_at.is_(None),
            )
            .limit(1)
        )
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

    async def list_series(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
        company_id: UUID | None = None,
        branch_id: UUID | None = None,
        doc_type: str | None = None,
        active: bool | None = None,
    ) -> Page[NumberSeries]:
        filters = {
            "company_id": company_id,
            "branch_id": branch_id,
            "doc_type": doc_type,
            "active": active,
        }
        return await self.series.search(
            {k: v for k, v in filters.items() if v is not None}, page=page, page_size=page_size
        )

    async def create_series(self, data: SeriesCreate) -> NumberSeries:
        self.series.check_create_scope(data.model_dump())  # scope.denied sebelum cek lain
        validate_doc_type(data.doc_type)
        parse_pattern(data.pattern, data.reset_period)
        async with self._config_write():
            await self._require_live_org(data.company_id, data.branch_id)
            siblings = await self.series.lock_scope(
                data.company_id, data.branch_id, data.doc_type, data.device_id
            )
            await self._check_reuse(data.pattern, data.active, siblings)
            try:
                return await self.series.create(data.model_dump())
            except IntegrityError as exc:
                if _is_unique_violation(exc):
                    raise SeriesExists() from exc
                raise

    async def update_series(
        self, series_id: UUID, data: SeriesUpdate, *, expected_version: int
    ) -> NumberSeries:
        async with self._config_write():
            found = await self.get_series(series_id)  # kolom scope-nya tak bisa berubah
            # Kunci dulu: penerbit nomor memegang FOR SHARE, jadi pengecekan counter di bawah
            # tak bisa mendahului penerbitan nomor pertama yang belum commit.
            rows = await self.series.lock_scope(
                found.company_id, found.branch_id, found.doc_type, found.device_id
            )
            current = next((r for r in rows if r.id == series_id), None)
            if current is None:
                raise RecordNotFound()
            values = data.model_dump(exclude_unset=True)
            reset = values.get("reset_period", current.reset_period)
            pattern = values.get("pattern", current.pattern)
            parse_pattern(pattern, reset)  # pola dan reset konsisten
            if reset != current.reset_period and await self.series.has_counters(series_id):
                raise ResetPeriodLocked()
            activating = values.get("active", False) and not current.active
            if activating:
                await self._require_live_org(current.company_id, current.branch_id)
            if activating or pattern != current.pattern:
                await self._check_reuse(
                    pattern,
                    values.get("active", current.active),
                    [r for r in rows if r.id != series_id],
                )
            try:
                return await self.series.update(
                    series_id, values, expected_version=expected_version
                )
            except IntegrityError as exc:
                if _violates(exc, SCOPE_INDEX):
                    raise SeriesExists() from exc
                raise

    async def deactivate_series(self, series_id: UUID, *, expected_version: int) -> NumberSeries:
        return await self.update_series(
            series_id, SeriesUpdate(active=False), expected_version=expected_version
        )

    @asynccontextmanager
    async def _config_write(self) -> AsyncIterator[None]:
        """Batasi tunggu lock (s.d. akhir transaksi) agar request konfigurasi tak menggantung."""
        await self.session.execute(sa.text(f"SET LOCAL lock_timeout = {CONFIG_LOCK_TIMEOUT_MS}"))
        try:
            yield
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == LOCK_NOT_AVAILABLE:
                raise SeriesBusy() from exc
            raise

    async def _require_live_org(self, company_id: UUID, branch_id: UUID | None) -> None:
        """FK tak menangkap company/cabang yang sudah di-soft-delete → cek lewat service org."""
        try:
            _, branch = await self._org(company_id, branch_id)
        except RecordNotFound as exc:
            raise RecordReferenceInvalid() from exc
        if branch is not None and branch.company_id != company_id:
            raise RecordReferenceInvalid()

    async def _check_reuse(
        self, pattern: str, active: bool, siblings: Sequence[NumberSeries]
    ) -> None:
        """Tolak pola yang bisa mengulang nomor yang sudah diterbitkan seri saudara.

        Saudara tanpa counter boleh berpola sama: ia nonaktif, dan saat diaktifkan cek ini berjalan
        dari sisinya terhadap seri yang sudah menerbitkan.
        """
        if active and any(s.active for s in siblings):
            raise SeriesExists()
        ids = [s.id for s in siblings if patterns_overlap(pattern, s.pattern)]
        if ids and await self.series.has_counters(*ids):
            raise PatternReused()

    # --- Konteks org & pola (dipakai penerbitan dan pratinjau) ---

    async def _org(self, company_id: UUID, branch_id: UUID | None) -> tuple[Company, Branch | None]:
        company = await CompanyService(self.session).get(company_id)
        branch = None
        if branch_id is not None:
            branch = await BranchService(self.session).get(branch_id)
        return company, branch

    @staticmethod
    def _render_context(
        parsed: ParsedPattern, company: Company, branch: Branch | None, at: datetime
    ) -> tuple[datetime, str, str]:
        """(waktu lokal, kode cabang, kode company); ditolak sebelum counter naik."""
        if "BRANCH" in parsed.tokens and branch is None:
            raise NumberingContextInvalid()
        branch_code, company_code = (branch.code if branch else ""), company.code
        validate_codes(parsed, branch=branch_code, company=company_code)
        # Periode & tanggal dalam zona cabang (bila diisi) lalu company (PRD §6.7: simpan UTC).
        local = at.astimezone(ZoneInfo((branch.timezone if branch else None) or company.timezone))
        return local, branch_code, company_code

    async def preview(
        self, pattern: str, reset_period: str, company_id: UUID, branch_id: UUID | None = None
    ) -> str:
        """Contoh nomor (SEQ = 1) tanpa menulis apa pun dan tanpa lock."""
        parsed = parse_pattern(pattern, reset_period)
        company, branch = await self._org(company_id, branch_id)
        if branch is not None and branch.company_id != company_id:
            raise NumberingContextInvalid()
        local, branch_code, company_code = self._render_context(
            parsed, company, branch, datetime.now(UTC)
        )
        return render(parsed, seq=1, local=local, branch=branch_code, company=company_code)

    # --- Penerbitan nomor ---

    async def next_number(
        self,
        doc_type: str,
        company_id: UUID,
        branch_id: UUID | None = None,
        device_id: str | None = None,
        at: datetime | None = None,
        *,
        taken: Taken | None = None,
    ) -> str:
        """Nomor berikutnya; dipanggil di transaksi yang sama dengan penyimpanan dokumen.

        `taken` = nomor mana yang sudah dipakai (kode yang diketik manual). Nomor itu dilewati;
        tanpa ini penerbitan akan selalu gagal di nomor yang sama, karena rollback mengembalikannya.

        Mengambil lock baris (seri, lalu counter) yang ditahan sampai commit/rollback. Pemanggil
        yang mengambil beberapa seri dalam satu transaksi WAJIB mengambilnya dalam urutan tetap
        (mis. urut `doc_type`) agar tidak deadlock.

        Scope data seri TIDAK diperiksa di sini: modul dokumen WAJIB memeriksa bahwa pemanggil
        berhak atas company/cabang dokumennya sebelum memanggil.
        """
        at = at or datetime.now(UTC)
        if at.tzinfo is None:
            raise ValueError("`at` must be timezone-aware")
        await ensure_tenant_bound(self.session)
        company, branch = await self._org(company_id, branch_id)
        if branch is not None and branch.company_id != company_id:
            raise NumberingContextInvalid()
        series = await self.series.resolve(company_id, doc_type, branch_id, device_id)
        if series is None:
            raise SeriesUnavailable()
        try:
            parsed = parse_pattern(series.pattern, series.reset_period)
        except InvalidPattern as exc:  # data rusak/di-edit manual
            raise NumberingContextInvalid() from exc
        local, branch_code, company_code = self._render_context(parsed, company, branch, at)

        def number(seq: int) -> str:
            return render(parsed, seq=seq, local=local, branch=branch_code, company=company_code)

        key = period_key(series.reset_period, local)
        seq = await self._take(series.id, key)
        if taken is not None and number(seq) in await taken([number(seq)]):
            seq = await self._skip_taken(series.id, key, seq + 1, number, taken)
        return number(seq)

    async def _skip_taken(
        self, series_id: UUID, key: str, start: int, number: Callable[[int], str], taken: Taken
    ) -> int:
        """Nomor bebas pertama mulai `start`; counter (sudah dikunci `_take`) maju melewatinya."""
        for first in range(start, start + SKIP_LIMIT, SKIP_BATCH):
            batch = {number(seq): seq for seq in range(first, first + SKIP_BATCH)}
            used = await taken(batch)
            free = next((seq for text, seq in batch.items() if text not in used), None)
            if free is not None:
                counter = await self._lock_counter(series_id, key)
                if counter is None:  # tak mungkin: `_take` baru saja membuat atau menaikkannya
                    raise RuntimeError("number counter vanished while locked")
                counter.next_value = free + 1
                await self.session.flush()
                return free
        logger.warning(
            "number series exhausted by manual codes", extra={"series_id": str(series_id)}
        )
        raise SeriesExhausted()

    async def _lock_counter(self, series_id: UUID, key: str) -> NumberSeriesCounter | None:
        c = NumberSeriesCounter  # model lain dari repository seri: kriteria tenant eksplisit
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
                if not _violates(exc, COUNTER_PERIOD_INDEX):
                    raise
                counter = await self._lock_counter(series_id, key)
                if counter is None:  # tak mungkin: counter tak pernah dihapus
                    raise RuntimeError("number counter vanished after unique violation") from exc
        value = counter.next_value
        counter.next_value = value + 1
        await self.session.flush()
        return value
