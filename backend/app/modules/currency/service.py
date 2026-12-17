"""Layanan kurs: set/upsert, `get_rate`, `convert` (PRD §7.15-7.17, ADR 0016).

Service tidak commit (transaksi pemanggil). Tanpa float: semua `Decimal`.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import round_money
from app.core.tenancy.context import get_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import CompanyAccessDenied, InvalidInput, PermissionDenied
from app.framework.repository import UNIQUE_VIOLATION, Page, TenantRepository
from app.modules.currency.errors import InvalidRate, RateNotFound, UnknownCurrency
from app.modules.currency.models import RATE_SOURCES, RATE_TYPES, Currency, ExchangeRate
from app.modules.currency.permissions import CURRENCY_CONFIGURE, CURRENCY_VIEW

RATE_QUANTUM = Decimal(1).scaleb(-10)  # NUMERIC(20,10)
MAX_RATE = Decimal(10) ** 10  # 10 digit bulat
ONE = Decimal(1)
MAX_LIST_PAGE = 10_000
MAX_LIST_PAGE_SIZE = 200


def quantize_rate(value: Decimal) -> Decimal:
    return value.quantize(RATE_QUANTUM, rounding=ROUND_HALF_EVEN)


def _code(value: str) -> str:
    return value.strip().upper()


RateLevel = Literal["tenant", "company"]


@dataclass(frozen=True)
class RateFilter:
    """Filter daftar kurs (semua opsional, digabung AND). Kode mata uang dinormalisasi upper.

    `currency`: baris yang `from` ATAU `to`-nya kode ini. `level`: `tenant` = company NULL,
    `company` = company terisi. `company_id` mempersempit ke satu company (scope dicek service).
    """

    from_currency: str | None = None
    to_currency: str | None = None
    currency: str | None = None
    rate_type: str | None = None
    company_id: UUID | None = None
    level: RateLevel | None = None
    date_from: date | None = None
    date_to: date | None = None


class RateRepository(TenantRepository[ExchangeRate]):
    model = ExchangeRate

    def select(self) -> sa.Select[ExchangeRate]:
        """Tambah visibilitas company (kolom company nullable → bukan `__scope_columns__`).

        Baris tenant-wide (company NULL) selalu terlihat; baris company hanya bila company ada di
        scope user (`all` = semua) dan, bila `X-Company-Id` aktif, sama dengan company aktif.
        Tanpa konteks/scope: hanya baris tenant-wide (fail-closed, ADR 0008 §6).
        """
        m = self.model
        stmt = super().select()
        ctx = get_context()
        scope = ctx.scope if ctx is not None else None
        if scope is None:
            return stmt.where(m.company_id.is_(None))
        allowed: sa.ColumnElement[bool] = m.company_id.is_(None)
        if ctx is not None and ctx.company_id is not None:
            if scope.all or ctx.company_id in scope.visible_companies:
                allowed = sa.or_(allowed, m.company_id == ctx.company_id)
        elif scope.all:
            return stmt
        elif scope.visible_companies:
            allowed = sa.or_(allowed, m.company_id.in_(scope.visible_companies))
        return stmt.where(allowed)

    async def list_filtered(
        self, flt: RateFilter, *, page: int = 1, page_size: int = 50
    ) -> Page[ExchangeRate]:
        """Daftar kurs ter-filter di atas `select()` (scope tetap berlaku), terbaru dulu."""
        await ensure_tenant_bound(self.session)
        m = self.model
        conds: list[sa.ColumnElement[bool]] = []
        if flt.from_currency is not None:
            conds.append(m.from_currency == flt.from_currency)
        if flt.to_currency is not None:
            conds.append(m.to_currency == flt.to_currency)
        if flt.currency is not None:
            conds.append(sa.or_(m.from_currency == flt.currency, m.to_currency == flt.currency))
        if flt.rate_type is not None:
            conds.append(m.rate_type == flt.rate_type)
        if flt.company_id is not None:
            conds.append(m.company_id == flt.company_id)
        if flt.level == "tenant":
            conds.append(m.company_id.is_(None))
        elif flt.level == "company":
            conds.append(m.company_id.is_not(None))
        if flt.date_from is not None:
            conds.append(m.rate_date >= flt.date_from)
        if flt.date_to is not None:
            conds.append(m.rate_date <= flt.date_to)
        stmt = (
            self.select()
            .where(*conds)
            .order_by(m.rate_date.desc(), m.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size + 1)
        )
        rows = (await self.session.scalars(stmt)).all()
        return Page(
            items=rows[:page_size], page=page, page_size=page_size, has_more=len(rows) > page_size
        )

    async def find_exact(
        self,
        company_id: UUID | None,
        from_currency: str,
        to_currency: str,
        rate_type: str,
        rate_date: date,
        *,
        for_update: bool = False,
    ) -> ExchangeRate | None:
        await ensure_tenant_bound(self.session)
        m = self.model
        stmt = (
            self.select()
            .where(
                m.company_id.is_(None) if company_id is None else m.company_id == company_id,
                m.from_currency == from_currency,
                m.to_currency == to_currency,
                m.rate_type == rate_type,
                m.rate_date == rate_date,
            )
            .execution_options(populate_existing=True)
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.scalars(stmt)).first()

    async def latest(
        self,
        company_id: UUID | None,
        from_currency: str,
        to_currency: str,
        rate_type: str,
        on_date: date,
    ) -> ExchangeRate | None:
        """Kurs terbaru (tanggal <= on_date), searah atau kebalikan; searah menang bila seri."""
        await ensure_tenant_bound(self.session)
        m = self.model
        stmt = (
            self.select()
            .where(
                m.company_id.is_(None) if company_id is None else m.company_id == company_id,
                m.rate_type == rate_type,
                m.rate_date <= on_date,
                sa.or_(
                    sa.and_(m.from_currency == from_currency, m.to_currency == to_currency),
                    sa.and_(m.from_currency == to_currency, m.to_currency == from_currency),
                ),
            )
            .order_by(m.rate_date.desc(), (m.from_currency == from_currency).desc(), m.id.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(stmt)).first()


class CurrencyService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.rates = RateRepository(session)

    # --- mata uang (global, baca saja) ---

    async def list_currencies(self, *, only_active: bool = True) -> list[Currency]:
        stmt = sa.select(Currency).order_by(Currency.code)
        if only_active:
            stmt = stmt.where(Currency.active.is_(True))
        return list((await self.session.scalars(stmt)).all())

    async def _require_currency(self, code: str) -> Currency:
        currency = await self.session.get(Currency, code)
        if currency is None or not currency.active:
            raise UnknownCurrency()
        return currency

    # --- scope ---

    @staticmethod
    def _check_company_scope(company_id: UUID | None, *, write: bool) -> None:
        """Fail-closed: tanpa scope ditolak; kurs tenant-wide tulis butuh scope `all`."""
        ctx = get_context()
        scope = ctx.scope if ctx is not None else None
        if company_id is None:
            if write and (scope is None or not scope.all):
                raise CompanyAccessDenied()
            return
        if scope is None or not scope.can_access_company(company_id):
            raise CompanyAccessDenied()

    # --- tulis ---

    async def set_rate(
        self,
        from_currency: str,
        to_currency: str,
        rate_date: date,
        rate: Decimal | str | int,
        *,
        rate_type: str = "transaction",
        company_id: UUID | None = None,
        source: str = "manual",
        permissions: Collection[str],
    ) -> ExchangeRate:
        """Upsert kurs (audit otomatis). `permissions` dari `AccessContext` (wajib `configure`)."""
        if CURRENCY_CONFIGURE not in permissions:
            raise PermissionDenied()
        self._check_company_scope(company_id, write=True)
        src, dst = _code(from_currency), _code(to_currency)
        if rate_type not in RATE_TYPES or source not in RATE_SOURCES or src == dst:
            raise InvalidRate()
        if isinstance(rate, float):
            raise TypeError("float is not allowed for exchange rates")
        if isinstance(rate, bool):
            raise InvalidRate()
        try:
            value = Decimal(rate)
            if not value.is_finite() or value >= MAX_RATE:
                raise InvalidRate()
            value = quantize_rate(value)
        except (InvalidOperation, TypeError, ValueError):
            raise InvalidRate() from None
        if value <= 0 or value >= MAX_RATE:  # pembulatan bisa naik ke 1e10 / turun ke 0
            raise InvalidRate()
        await self._require_currency(src)
        await self._require_currency(dst)
        values = {"rate": value, "source": source}
        for attempt in (1, 2):
            current = await self.rates.find_exact(
                company_id, src, dst, rate_type, rate_date, for_update=True
            )
            if current is not None:
                return await self.rates.update(current.id, values, expected_version=current.version)
            try:
                return await self.rates.create(
                    {
                        **values,
                        "company_id": company_id,
                        "from_currency": src,
                        "to_currency": dst,
                        "rate_type": rate_type,
                        "rate_date": rate_date,
                    }
                )
            except IntegrityError as exc:  # pragma: no cover - balapan insert bersamaan
                if attempt == 2 or getattr(exc.orig, "sqlstate", None) != UNIQUE_VIOLATION:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    # --- baca ---

    async def list_rates(
        self,
        *,
        permissions: Collection[str],
        page: int = 1,
        page_size: int = 50,
        flt: RateFilter | None = None,
    ) -> Page[ExchangeRate]:
        """Daftar kurs terlihat (scope), urut `rate_date` lalu id menurun.

        Filter tak valid → `InvalidInput` (422 `request.invalid`): jenis kurs salah,
        `date_from` > `date_to`, `company_id` dengan `level=tenant`. `company_id` di luar scope →
        `CompanyAccessDenied` (403, sama dengan lookup) — bukan daftar kosong diam-diam.
        """
        if CURRENCY_VIEW not in permissions:
            raise PermissionDenied()
        if not 1 <= page <= MAX_LIST_PAGE or not 1 <= page_size <= MAX_LIST_PAGE_SIZE:
            raise InvalidInput()
        flt = flt or RateFilter()
        if flt.rate_type is not None and flt.rate_type not in RATE_TYPES:
            raise InvalidInput()
        if flt.date_from and flt.date_to and flt.date_from > flt.date_to:
            raise InvalidInput()
        if flt.company_id is not None:
            if flt.level == "tenant":
                raise InvalidInput()
            self._check_company_scope(flt.company_id, write=False)
        flt = RateFilter(
            from_currency=_code(flt.from_currency) if flt.from_currency else None,
            to_currency=_code(flt.to_currency) if flt.to_currency else None,
            currency=_code(flt.currency) if flt.currency else None,
            rate_type=flt.rate_type,
            company_id=flt.company_id,
            level=flt.level,
            date_from=flt.date_from,
            date_to=flt.date_to,
        )
        return await self.rates.list_filtered(flt, page=page, page_size=page_size)

    async def get_rate(
        self,
        from_currency: str,
        to_currency: str,
        on_date: date,
        rate_type: str = "transaction",
        company_id: UUID | None = None,
    ) -> Decimal:
        """Kurs 1 `from` = N `to` pada `on_date`: terbaru dengan tanggal <= `on_date`.

        Urutan: kurs company (bila `company_id`) lalu tenant-wide; di tiap level kurs searah atau
        kebalikannya (1/kurs, 10 desimal, ROUND_HALF_EVEN). Mata uang sama → 1. Tanpa kurs →
        `RateNotFound`. `company_id` di luar scope → `CompanyAccessDenied` (fail-closed).
        """
        src, dst = _code(from_currency), _code(to_currency)
        if rate_type not in RATE_TYPES:
            raise InvalidRate()
        if company_id is not None:
            self._check_company_scope(company_id, write=False)
        if src == dst:
            return ONE
        levels: tuple[UUID | None, ...] = (company_id, None) if company_id else (None,)
        for level in levels:
            row = await self.rates.latest(level, src, dst, rate_type, on_date)
            if row is None:
                continue
            if row.from_currency == src:
                return quantize_rate(row.rate)
            return quantize_rate(ONE / row.rate)
        raise RateNotFound()

    async def convert(
        self,
        amount: Decimal | str | int,
        from_currency: str,
        to_currency: str,
        on_date: date,
        rate_type: str = "transaction",
        company_id: UUID | None = None,
    ) -> Decimal:
        """Konversi `amount`, dibulatkan ke presisi mata uang tujuan (`money.round_money`)."""
        if isinstance(amount, float):
            raise TypeError("float is not allowed for money")
        rate = await self.get_rate(from_currency, to_currency, on_date, rate_type, company_id)
        try:
            return round_money(Decimal(amount) * rate, _code(to_currency))
        except ValueError:
            raise UnknownCurrency() from None
