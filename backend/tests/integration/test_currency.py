"""Integrasi mata uang & kurs: RLS, unik, lookup (fallback/inverse/identitas), pembulatan, izin."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.errors import CompanyAccessDenied, PermissionDenied, RecordReferenceInvalid
from app.modules.currency.errors import InvalidRate, RateNotFound, UnknownCurrency
from app.modules.currency.permissions import CURRENCY_CONFIGURE, CURRENCY_VIEW
from app.modules.currency.service import CurrencyService
from app.modules.org.schemas import CompanyCreate
from app.modules.org.services import CompanyService, create_tenant
from tests.integration.conftest import APP_TEST_ROLE, unlimited_plan
from tests.integration.test_rls_meta import _alembic_config

Factory = async_sessionmaker[AsyncSession]
CONF = frozenset({CURRENCY_CONFIGURE, CURRENCY_VIEW})
D = date
ALL_SCOPE = DataScope(all=True)


@pytest.fixture(scope="session")
def currency_tables(database_url: str, rls_tables: None) -> Iterator[None]:
    def upgrade(connection: Connection) -> None:
        command.upgrade(_alembic_config(connection), "head")

    async def setup() -> None:
        engine = create_async_engine(database_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(upgrade)
                await conn.execute(text(f"GRANT SELECT ON tenants, currencies TO {APP_TEST_ROLE}"))
                await conn.execute(
                    text(
                        f"GRANT SELECT, INSERT, UPDATE ON companies, exchange_rates "
                        f"TO {APP_TEST_ROLE}"
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(setup())
    yield


@pytest.fixture
def factory(session_factory: Factory, currency_tables: None) -> Factory:
    return session_factory


@asynccontextmanager
async def scope(
    factory: Factory,
    tenant: UUID,
    *,
    data_scope: DataScope | None = ALL_SCOPE,
    commit: bool = True,
) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        with tenant_context(tenant, user_id=uuid7(), scope=data_scope):
            yield session
            if commit:
                await session.commit()
            else:
                await session.rollback()


async def make_tenant(admin: AsyncEngine, factory: Factory) -> tuple[UUID, UUID]:
    async with AsyncSession(admin) as session:
        tenant = (await create_tenant(session, name="T", slug=f"t-{uuid7().hex}")).id
        await unlimited_plan(session, tenant)
        await session.commit()
    async with scope(factory, tenant) as s:
        company = (
            await CompanyService(s).create(CompanyCreate(code="HQ", legal_name="PT Contoh"))
        ).id
    return tenant, company


async def put(
    factory: Factory, tenant: UUID, src: str, dst: str, day: date, rate: str, **kw: object
) -> None:
    async with scope(factory, tenant) as s:
        await CurrencyService(s).set_rate(src, dst, day, rate, permissions=CONF, **kw)  # type: ignore[arg-type]


async def get(factory: Factory, tenant: UUID, *args: object, **kw: object) -> Decimal:
    async with scope(factory, tenant, commit=False) as s:
        return await CurrencyService(s).get_rate(*args, **kw)  # type: ignore[arg-type]


async def test_rls_isolates_rates_between_tenants(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    a, _ = await make_tenant(admin_engine, factory)
    b, _ = await make_tenant(admin_engine, factory)
    await put(factory, a, "USD", "IDR", D(2026, 12, 1), "16000")
    assert await get(factory, a, "USD", "IDR", D(2026, 12, 1)) == Decimal("16000")
    with pytest.raises(RateNotFound):
        await get(factory, b, "USD", "IDR", D(2026, 12, 1))
    async with factory() as raw:  # tanpa konteks tenant: RLS menyembunyikan semua baris
        assert (await raw.execute(text("SELECT count(*) FROM exchange_rates"))).scalar() == 0


async def test_app_runtime_cannot_write_currencies(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, _ = await make_tenant(admin_engine, factory)
    async with scope(factory, t, commit=False) as s:
        assert {c.code for c in await CurrencyService(s).list_currencies()} >= {"IDR", "USD"}
        with pytest.raises(DBAPIError):
            await s.execute(
                text("INSERT INTO currencies (code, name, minor_unit) VALUES ('XXX','x',2)")
            )


async def test_upsert_overwrites_same_key_and_keeps_types_separate(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, _ = await make_tenant(admin_engine, factory)
    day = D(2026, 12, 2)
    await put(factory, t, "USD", "IDR", day, "16000")
    await put(factory, t, "USD", "IDR", day, "16100.12345678905")
    await put(factory, t, "USD", "IDR", day, "15900", rate_type="tax")
    assert await get(factory, t, "USD", "IDR", day) == Decimal("16100.1234567890")  # half-even
    assert await get(factory, t, "USD", "IDR", day, "tax") == Decimal("15900")
    async with scope(factory, t, commit=False) as s:
        n = (await s.execute(text("SELECT count(*) FROM exchange_rates"))).scalar()
        assert n == 2


async def test_unique_index_rejects_duplicates_including_null_company(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, company = await make_tenant(admin_engine, factory)
    ins = (
        "INSERT INTO exchange_rates (id, tenant_id, company_id, from_currency, to_currency, "
        "rate_date, rate) VALUES (:id, :t, :c, 'USD', 'IDR', '2026-12-01', 1)"
    )
    async with scope(factory, t) as s:
        for c in (None, company):
            await s.execute(text(ins), {"id": uuid7(), "t": t, "c": c})
    for c in (None, company):
        async with scope(factory, t, commit=False) as s:
            with pytest.raises(IntegrityError):
                await s.execute(text(ins), {"id": uuid7(), "t": t, "c": c})


async def test_check_constraints(admin_engine: AsyncEngine, factory: Factory) -> None:
    t, _ = await make_tenant(admin_engine, factory)
    bad = [
        ("USD", "USD", "1", "transaction"),
        ("USD", "IDR", "0", "transaction"),
        ("USD", "IDR", "-1", "transaction"),
        ("USD", "IDR", "1", "other"),
        ("USD", "ZZZ", "1", "transaction"),
    ]
    for src, dst, rate, kind in bad:
        async with scope(factory, t, commit=False) as s:
            with pytest.raises(IntegrityError):
                await s.execute(
                    text(
                        "INSERT INTO exchange_rates (id, tenant_id, from_currency, to_currency, "
                        "rate_date, rate, rate_type) VALUES (:id, :t, :f, :to, '2026-12-01', "
                        ":r, :k)"
                    ),
                    {"id": uuid7(), "t": t, "f": src, "to": dst, "r": rate, "k": kind},
                )


async def test_lookup_latest_on_or_before_date(admin_engine: AsyncEngine, factory: Factory) -> None:
    t, _ = await make_tenant(admin_engine, factory)
    await put(factory, t, "USD", "IDR", D(2026, 12, 1), "16000")
    await put(factory, t, "USD", "IDR", D(2026, 12, 5), "16200")
    assert await get(factory, t, "USD", "IDR", D(2026, 12, 4)) == Decimal("16000")
    assert await get(factory, t, "usd", "idr", D(2026, 12, 5)) == Decimal("16200")
    assert await get(factory, t, "USD", "IDR", D(2026, 12, 31)) == Decimal("16200")
    with pytest.raises(RateNotFound):
        await get(factory, t, "USD", "IDR", D(2026, 11, 30))
    with pytest.raises(RateNotFound):
        await get(factory, t, "USD", "IDR", D(2026, 12, 5), "tax")


async def test_identity_and_inverse(admin_engine: AsyncEngine, factory: Factory) -> None:
    t, _ = await make_tenant(admin_engine, factory)
    assert await get(factory, t, "IDR", "IDR", D(2026, 1, 1)) == Decimal(1)
    await put(factory, t, "USD", "IDR", D(2026, 12, 1), "16000")
    assert await get(factory, t, "IDR", "USD", D(2026, 12, 1)) == Decimal("0.0000625000")
    await put(factory, t, "EUR", "IDR", D(2026, 12, 1), "3")
    assert await get(factory, t, "IDR", "EUR", D(2026, 12, 1)) == Decimal("0.3333333333")
    # kurs searah yang lebih baru menang atas kebalikan yang lebih lama
    await put(factory, t, "IDR", "USD", D(2026, 12, 3), "0.00007")
    assert await get(factory, t, "IDR", "USD", D(2026, 12, 3)) == Decimal("0.0000700000")
    assert await get(factory, t, "IDR", "USD", D(2026, 12, 2)) == Decimal("0.0000625000")


async def test_company_rate_overrides_tenant_wide_with_fallback(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, company = await make_tenant(admin_engine, factory)
    day = D(2026, 12, 1)
    await put(factory, t, "USD", "IDR", day, "16000")
    assert await get(factory, t, "USD", "IDR", day, company_id=company) == Decimal("16000")
    await put(factory, t, "USD", "IDR", day, "16500", company_id=company)
    assert await get(factory, t, "USD", "IDR", day, company_id=company) == Decimal("16500")
    assert await get(factory, t, "USD", "IDR", day) == Decimal("16000")
    # kurs company yang lebih lama tetap menang atas tenant-wide yang lebih baru
    await put(factory, t, "USD", "IDR", D(2026, 12, 9), "17000")
    assert await get(factory, t, "USD", "IDR", D(2026, 12, 9), company_id=company) == Decimal(
        "16500"
    )


async def test_convert_rounds_to_target_currency_precision(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, _ = await make_tenant(admin_engine, factory)
    day = D(2026, 12, 1)
    await put(factory, t, "USD", "IDR", day, "16123.5")
    await put(factory, t, "USD", "JPY", day, "150.25")
    async with scope(factory, t, commit=False) as s:
        svc = CurrencyService(s)
        assert await svc.convert("10.01", "USD", "IDR", day) == Decimal("161396")  # 161396.235
        assert await svc.convert(Decimal("1000"), "IDR", "USD", day) == Decimal("0.06")
        assert await svc.convert("1", "USD", "JPY", day) == Decimal("150")
        assert await svc.convert("2.345", "USD", "USD", day) == Decimal("2.35")  # identitas
        with pytest.raises(TypeError):
            await svc.convert(1.5, "USD", "IDR", day)  # type: ignore[arg-type]


async def test_permission_scope_and_validation_denied_paths(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, company = await make_tenant(admin_engine, factory)
    day = D(2026, 12, 1)
    async with scope(factory, t, commit=False) as s:
        svc = CurrencyService(s)
        with pytest.raises(PermissionDenied):
            await svc.set_rate("USD", "IDR", day, "1", permissions={CURRENCY_VIEW})
        with pytest.raises(PermissionDenied):
            await svc.list_rates(permissions=frozenset())
        for args in (
            ("USD", "USD", "1"),
            ("USD", "IDR", "0"),
            ("USD", "IDR", "1e12"),
            ("USD", "IDR", "NaN"),
            ("USD", "IDR", "abc"),
        ):
            with pytest.raises(InvalidRate):
                await svc.set_rate(args[0], args[1], day, args[2], permissions=CONF)
        with pytest.raises(InvalidRate):
            await svc.set_rate("USD", "IDR", day, "1", rate_type="x", permissions=CONF)
        with pytest.raises(UnknownCurrency):
            await svc.set_rate("USD", "ZZZ", day, "1", permissions=CONF)
        with pytest.raises(TypeError):
            await svc.set_rate("USD", "IDR", day, 1.5, permissions=CONF)  # type: ignore[arg-type]
    # scope: tanpa scope / scope kosong / scope company terbatas (fail-closed)
    for ds in (None, DataScope()):
        async with scope(factory, t, data_scope=ds, commit=False) as s:
            with pytest.raises(CompanyAccessDenied):
                await CurrencyService(s).set_rate("USD", "IDR", day, "1", permissions=CONF)
            with pytest.raises(CompanyAccessDenied):
                await CurrencyService(s).get_rate("USD", "IDR", day, company_id=company)
    limited = DataScope.from_rows([(company, None, None)])
    async with scope(factory, t, data_scope=limited, commit=False) as s:
        svc = CurrencyService(s)
        await svc.set_rate("USD", "IDR", day, "1", company_id=company, permissions=CONF)
        with pytest.raises(CompanyAccessDenied):  # tenant-wide butuh scope all
            await svc.set_rate("USD", "IDR", day, "1", permissions=CONF)
        with pytest.raises(CompanyAccessDenied):
            await svc.set_rate("USD", "IDR", day, "1", company_id=uuid7(), permissions=CONF)
        assert await svc.get_rate("USD", "IDR", day, company_id=company) == Decimal(1)


async def test_list_rates_respects_company_scope(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, company_a = await make_tenant(admin_engine, factory)
    async with scope(factory, t) as s:
        company_b = (await CompanyService(s).create(CompanyCreate(code="B", legal_name="PT B"))).id
    day = D(2026, 12, 1)
    await put(factory, t, "USD", "IDR", day, "16000")  # tenant-wide
    await put(factory, t, "USD", "IDR", day, "16100", company_id=company_a)
    await put(factory, t, "USD", "IDR", day, "16200", company_id=company_b)

    async def listed(ds: DataScope | None) -> set[Decimal]:
        async with scope(factory, t, data_scope=ds, commit=False) as s:
            page = await CurrencyService(s).list_rates(permissions=CONF)
            return {r.rate.quantize(Decimal(1)) for r in page.items}

    assert await listed(DataScope(all=True)) == {16000, 16100, 16200}
    assert await listed(DataScope.from_rows([(company_a, None, None)])) == {16000, 16100}
    assert await listed(DataScope()) == {16000}
    assert await listed(None) == {16000}
    # company B tak bisa dibaca lewat get_rate dengan scope company A
    only_a = DataScope.from_rows([(company_a, None, None)])
    async with scope(factory, t, data_scope=only_a, commit=False) as s:
        with pytest.raises(CompanyAccessDenied):
            await CurrencyService(s).get_rate("USD", "IDR", day, company_id=company_b)


async def test_rate_rounding_overflow_and_bool_are_invalid(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, _ = await make_tenant(admin_engine, factory)
    async with scope(factory, t, commit=False) as s:
        svc = CurrencyService(s)
        for bad in ("9999999999.99999999999", "0.00000000004", True):
            with pytest.raises(InvalidRate):
                await svc.set_rate("USD", "IDR", D(2026, 12, 1), bad, permissions=CONF)  # type: ignore[arg-type]


async def test_unknown_functional_currency_is_reference_invalid(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, _ = await make_tenant(admin_engine, factory)
    async with scope(factory, t, commit=False) as s:
        with pytest.raises(RecordReferenceInvalid):
            await CompanyService(s).create(
                CompanyCreate(code="X", legal_name="PT X", functional_currency="ZZZ")
            )
