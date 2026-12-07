"""Layanan kurs: set/upsert, `get_rate`, `convert` (PRD §7.15-7.17, ADR 0016).

Service tidak commit (transaksi pemanggil). Tanpa float: semua `Decimal`.
"""

from collections.abc import Collection
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import round_money
from app.core.tenancy.context import get_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import CompanyAccessDenied, PermissionDenied
from app.framework.repository import UNIQUE_VIOLATION, Page, TenantRepository
from app.modules.currency.errors import InvalidRate, RateNotFound, UnknownCurrency
from app.modules.currency.models import RATE_SOURCES, RATE_TYPES, Currency, ExchangeRate
from app.modules.currency.permissions import CURRENCY_CONFIGURE, CURRENCY_VIEW

RATE_QUANTUM = Decimal(1).scaleb(-10)  # NUMERIC(20,10)
MAX_RATE = Decimal(10) ** 10  # 10 digit bulat
ONE = Decimal(1)


def quantize_rate(value: Decimal) -> Decimal:
    return value.quantize(RATE_QUANTUM, rounding=ROUND_HALF_EVEN)


def _code(value: str) -> str:
    return value.strip().upper()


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
        self, *, permissions: Collection[str], page: int = 1, page_size: int = 50
    ) -> Page[ExchangeRate]:
        if CURRENCY_VIEW not in permissions:
            raise PermissionDenied()
        return await self.rates.list(page=page, page_size=page_size)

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
