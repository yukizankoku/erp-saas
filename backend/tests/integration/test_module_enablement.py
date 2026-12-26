"""Aktivasi modul & menu dinamis pada PostgreSQL + RLS (CORE-MOD-02/03, ADR 0012)."""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
import pytest
from alembic import command
from fastapi import Depends, FastAPI
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.db import get_session
from app.core.ids import uuid7
from app.core.modules.manifest import MenuItem, ModuleManifest
from app.core.modules.registry import ModuleRegistry
from app.core.tenancy.context import tenant_context
from app.framework.errors import PlanLimitExceeded, register_record_error_handlers
from app.modules.enablement.errors import (
    ModuleCoreImmutable,
    ModuleDependencyMissing,
    ModuleInUse,
    ModuleTenantDisabled,
    ModuleUnknown,
)
from app.modules.enablement.guard import require_module
from app.modules.enablement.service import ModuleService
from app.modules.org.schemas import CompanyCreate
from app.modules.org.services import CompanyService, create_tenant
from tests.integration.conftest import APP_TEST_ROLE, unlimited_plan
from tests.integration.test_rls_meta import _alembic_config

Factory = async_sessionmaker[AsyncSession]

PERMS = {"core.org.view", "sales.order.view", "pos.till.view", "crm.lead.view"}


def _mf(key: str, *deps: str, core: bool = False, view: str | None = None) -> ModuleManifest:
    menu = ()
    if view:
        menu = (MenuItem(key=f"{key}.m", label=key, order=1, route=f"/{key}", permission=view),)
    return ModuleManifest(
        key=key, name=key, version="1", icon="i", core=core, depends_on=deps, menu=menu
    )


# core(base) <- sales <- pos ; crm (independen)
REG = ModuleRegistry(
    [
        _mf("base", core=True, view="core.org.view"),
        _mf("sales", "base", view="sales.order.view"),
        _mf("pos", "sales", view="pos.till.view"),
        _mf("crm", view="crm.lead.view"),
    ],
    is_view_permission=lambda c: c in PERMS,
)


@pytest.fixture(scope="session")
def mod_tables(database_url: str, rls_tables: None) -> Iterator[None]:
    def upgrade(connection: Connection) -> None:
        command.upgrade(_alembic_config(connection), "head")

    async def setup() -> None:
        engine = create_async_engine(database_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(upgrade)
                await conn.execute(text(f"GRANT SELECT ON tenants TO {APP_TEST_ROLE}"))
                await conn.execute(
                    text(
                        f"GRANT SELECT, INSERT, UPDATE ON companies, tenant_modules "
                        f"TO {APP_TEST_ROLE}"
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(setup())
    yield


@pytest.fixture
def factory(session_factory: Factory, mod_tables: None) -> Factory:
    return session_factory


@asynccontextmanager
async def scope(
    factory: Factory, tenant: UUID, *, commit: bool = True
) -> AsyncIterator[AsyncSession]:
    from app.core.tenancy.scope import DataScope

    async with factory() as session:
        # Admin tenant penuh: scope semua company (set_enabled per company menolak tanpa scope).
        with tenant_context(tenant, user_id=uuid7(), scope=DataScope.from_rows([], scope_all=True)):
            yield session
            if commit:
                await session.commit()
            else:
                await session.rollback()


NON_CORE = ("sales", "pos", "crm")


async def set_plan(admin: AsyncEngine, tenant: UUID, modules: tuple[str, ...] = NON_CORE) -> None:
    """Paket tenant (lewat role admin) dengan allowlist modul dari `overrides`."""
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenant_plans (tenant_id, plan_code, status, overrides) "
                "VALUES (:t, 'enterprise', 'active', CAST(:o AS jsonb)) "
                "ON CONFLICT (tenant_id) DO UPDATE SET overrides = excluded.overrides"
            ),
            {"t": tenant, "o": json.dumps({"modules": list(modules)})},
        )


async def make_tenant(
    admin: AsyncEngine, factory: Factory, modules: tuple[str, ...] | None = NON_CORE
) -> tuple[UUID, UUID, UUID]:
    """`modules=None` = tanpa baris `tenant_plans` (fail-closed)."""
    async with AsyncSession(admin) as session:
        tenant = (await create_tenant(session, name="T", slug=f"t-{uuid7().hex}")).id
        await unlimited_plan(session, tenant)
        await session.commit()
    if modules is not None:
        await set_plan(admin, tenant, modules)
    async with scope(factory, tenant) as s:
        c1 = (await CompanyService(s).create(CompanyCreate(code="A", legal_name="PT A"))).id
        c2 = (await CompanyService(s).create(CompanyCreate(code="B", legal_name="PT B"))).id
    return tenant, c1, c2


async def set_(
    factory: Factory, tenant: UUID, key: str, enabled: bool, company: UUID | None = None
) -> None:
    async with scope(factory, tenant) as s:
        await ModuleService(s, REG).set_enabled(
            key, enabled, company, permissions={"core.modules.configure"}
        )


async def enabled(factory: Factory, tenant: UUID, company: UUID | None = None) -> frozenset[str]:
    async with scope(factory, tenant, commit=False) as s:
        return await ModuleService(s, REG).enabled_modules(company)


async def test_default_disabled_core_always_on_and_core_immutable(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, *_ = await make_tenant(admin_engine, factory)
    assert await enabled(factory, t) == {"base"}
    with pytest.raises(ModuleCoreImmutable):
        await set_(factory, t, "base", False)
    with pytest.raises(ModuleUnknown):
        await set_(factory, t, "ghost", True)


async def test_dependency_rules_on_enable_and_disable(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, *_ = await make_tenant(admin_engine, factory)
    with pytest.raises(ModuleDependencyMissing):
        await set_(factory, t, "pos", True)  # sales belum aktif
    await set_(factory, t, "sales", True)
    await set_(factory, t, "pos", True)
    assert await enabled(factory, t) == {"base", "sales", "pos"}
    with pytest.raises(ModuleInUse):
        await set_(factory, t, "sales", False)  # pos bergantung
    await set_(factory, t, "pos", False)
    await set_(factory, t, "sales", False)
    await set_(factory, t, "sales", True)  # re-enable memakai ulang baris (unik)
    assert await enabled(factory, t) == {"base", "sales"}


async def test_company_override_can_only_disable(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, c1, c2 = await make_tenant(admin_engine, factory)
    with pytest.raises(ModuleTenantDisabled):
        await set_(factory, t, "crm", True, c1)  # tenant belum aktif: company tak bisa melampaui
    await set_(factory, t, "crm", True)
    await set_(factory, t, "sales", True)
    await set_(factory, t, "pos", True)
    await set_(factory, t, "crm", False, c1)  # company menonaktifkan
    assert await enabled(factory, t, c1) == {"base", "sales", "pos"}
    assert "crm" in await enabled(factory, t, c2) and "crm" in await enabled(factory, t)
    # dependensi per company: sales tak bisa dinonaktifkan di c1 selama pos aktif di c1
    with pytest.raises(ModuleInUse):
        await set_(factory, t, "sales", False, c1)
    await set_(factory, t, "pos", False, c1)
    await set_(factory, t, "sales", False, c1)
    with pytest.raises(ModuleDependencyMissing):
        await set_(factory, t, "pos", True, c1)  # sales nonaktif di c1
    # tenant menonaktifkan crm: company tak bisa "menyalakan" lagi, baris company diabaikan
    await set_(factory, t, "crm", False)
    assert "crm" not in await enabled(factory, t, c2)
    with pytest.raises(ModuleTenantDisabled):
        await set_(factory, t, "crm", True, c1)


async def test_menu_only_enabled_modules_and_permitted_items(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, c1, _ = await make_tenant(admin_engine, factory)
    await set_(factory, t, "sales", True)
    await set_(factory, t, "crm", True)
    await set_(factory, t, "crm", False, c1)
    async with scope(factory, t, commit=False) as s:
        svc = ModuleService(s, REG)
        keys = lambda nodes: [n.key for n in nodes]  # noqa: E731
        assert keys(await svc.menu_for(PERMS)) == ["base.m", "crm.m", "sales.m"]
        assert keys(await svc.menu_for(PERMS, c1)) == ["base.m", "sales.m"]
        assert keys(await svc.menu_for({"sales.order.view", "pos.till.view"})) == ["sales.m"]
        assert await svc.menu_for(set()) == []


async def test_guarded_endpoint_returns_404_when_disabled(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, c1, _ = await make_tenant(admin_engine, factory)
    app = FastAPI()
    register_record_error_handlers(app)
    state: dict[str, UUID | None] = {"tenant": t, "company": None}

    async def ctx() -> AsyncIterator[None]:  # pengganti require_permission (menetapkan konteks)
        tenant = state["tenant"]
        if tenant is None:
            yield
            return
        with tenant_context(tenant, user_id=uuid7(), company_id=state["company"]):
            yield

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = session_dep

    @app.get("/crm/leads")
    async def leads(
        _c: None = Depends(ctx), _m: None = Depends(require_module("crm", registry=REG))
    ) -> dict[str, bool]:
        return {"ok": True}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        assert (await client.get("/crm/leads")).status_code == 404  # nonaktif (default)
        await set_(factory, t, "crm", True)
        assert (await client.get("/crm/leads")).status_code == 200
        await set_plan(admin_engine, t, ())  # downgrade: baris tetap, rute 404
        assert (await client.get("/crm/leads")).status_code == 404
        await set_plan(admin_engine, t)  # upgrade: aktif lagi tanpa menulis ulang baris
        assert (await client.get("/crm/leads")).status_code == 200
        await set_(factory, t, "crm", False, c1)
        state["company"] = c1
        assert (await client.get("/crm/leads")).status_code == 404  # nonaktif di company
        state["company"] = None
        # tanpa company + ada disable company → fail-closed
        assert (await client.get("/crm/leads")).status_code == 404
        state["tenant"] = None  # tanpa konteks tenant → fail-closed
        assert (await client.get("/crm/leads")).status_code == 404


async def test_tenant_isolation_rls_and_audit(admin_engine: AsyncEngine, factory: Factory) -> None:
    t1, *_ = await make_tenant(admin_engine, factory)
    t2, *_ = await make_tenant(admin_engine, factory)
    await set_(factory, t1, "crm", True)
    assert await enabled(factory, t2) == {"base"}  # tenant lain tak terpengaruh
    async with factory() as raw:  # tanpa konteks tenant: RLS menyembunyikan semua baris
        assert (await raw.execute(text("SELECT count(*) FROM tenant_modules"))).scalar_one() == 0
    async with scope(factory, t2, commit=False) as s:
        assert (await s.execute(text("SELECT count(*) FROM tenant_modules"))).scalar_one() == 0
    async with scope(factory, t1, commit=False) as s:
        assert (await s.execute(text("SELECT count(*) FROM tenant_modules"))).scalar_one() == 1
    await set_(factory, t1, "crm", False)
    async with AsyncSession(admin_engine) as admin:
        rows = (
            await admin.execute(
                text(
                    "SELECT count(*) FROM audit_log "
                    "WHERE tenant_id = :t AND entity_type = 'tenant_modules'"
                ),
                {"t": t1},
            )
        ).scalar_one()
    assert rows == 2  # create + update tercatat otomatis


async def test_dependency_closure_when_reading(admin_engine: AsyncEngine, factory: Factory) -> None:
    t, c1, c2 = await make_tenant(admin_engine, factory)
    await set_(factory, t, "sales", True)
    await set_(factory, t, "pos", True)
    # company c1 menonaktifkan sales lewat baris langsung (pos tetap tercatat aktif di c1)
    async with scope(factory, t) as s:
        svc = ModuleService(s, REG)
        await svc.set_enabled("pos", False, c1, permissions={"core.modules.configure"})
        await svc.set_enabled("sales", False, c1, permissions={"core.modules.configure"})
    assert await enabled(factory, t, c1) == {"base"}
    assert await enabled(factory, t, c2) == {"base", "sales", "pos"}
    # baris pos aktif tetapi sales mati di c1 (data yang tak konsisten): pos tetap ikut mati
    async with scope(factory, t) as s:
        rows = await ModuleService(s, REG).rows.all_rows()
        pos_c1 = next(r for r in rows if r.module_key == "pos" and r.company_id == c1)
        await ModuleService(s, REG).rows.update(
            pos_c1.id, {"enabled": True}, expected_version=pos_c1.version
        )
    assert await enabled(factory, t, c1) == {"base"}


async def test_service_requires_configure_permission_and_company_scope(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    from app.core.tenancy.scope import DataScope
    from app.framework.errors import CompanyAccessDenied, PermissionDenied, ScopeDenied

    t, c1, c2 = await make_tenant(admin_engine, factory)
    async with scope(factory, t, commit=False) as s:
        with pytest.raises(PermissionDenied):
            await ModuleService(s, REG).set_enabled("crm", True, permissions={"core.modules.view"})
    async with factory() as s:
        with tenant_context(t, user_id=uuid7()), pytest.raises(CompanyAccessDenied):
            # Tanpa DataScope di konteks → fail-closed.
            await ModuleService(s, REG).set_enabled(
                "crm", False, c2, permissions={"core.modules.configure"}
            )
        only_c1 = DataScope.from_rows([(c1, None, None)], scope_all=False)
        with tenant_context(t, user_id=uuid7(), scope=only_c1):
            svc = ModuleService(s, REG)
            with pytest.raises(ScopeDenied):  # level tenant wajib scope_all
                await svc.set_enabled("crm", True, permissions={"core.modules.configure"})
            with pytest.raises(CompanyAccessDenied):
                await svc.set_enabled("crm", False, c2, permissions={"core.modules.configure"})
            await s.commit()


async def test_guard_without_company_denies_when_any_company_disabled(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, c1, _ = await make_tenant(admin_engine, factory)
    await set_(factory, t, "crm", True)
    async with scope(factory, t, commit=False) as s:
        assert "crm" in await ModuleService(s, REG).enabled_modules(None, strict_unscoped=True)
    await set_(factory, t, "crm", False, c1)
    async with scope(factory, t, commit=False) as s:
        svc = ModuleService(s, REG)
        assert "crm" not in await svc.enabled_modules(None, strict_unscoped=True)
        assert "crm" in await svc.enabled_modules(None)  # pembacaan non-guard tak berubah


async def _module_rows(admin: AsyncEngine, tenant: UUID) -> list[tuple[str, bool, int]]:
    async with admin.connect() as conn:
        result = await conn.execute(
            text(
                "SELECT module_key, enabled, version FROM tenant_modules "
                "WHERE tenant_id = :t ORDER BY module_key"
            ),
            {"t": tenant},
        )
        return [(r[0], r[1], r[2]) for r in result]


async def test_enable_outside_plan_allowlist_is_rejected(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, c1, _ = await make_tenant(admin_engine, factory, ("sales",))
    await set_(factory, t, "sales", True)
    for company in (None, c1):  # paket diperiksa lebih dulu daripada aturan tenant/company
        with pytest.raises(PlanLimitExceeded) as exc:
            await set_(factory, t, "crm", True, company)
        assert exc.value.details == {"key": "modules", "module": "crm", "limit": 1, "current": 1}
    await set_(factory, t, "crm", False)  # menonaktifkan selalu boleh
    assert await enabled(factory, t) == {"base", "sales"}
    assert await _module_rows(admin_engine, t) == [("crm", False, 1), ("sales", True, 1)]


async def test_downgrade_deactivates_without_touching_rows_and_upgrade_restores(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, c1, _ = await make_tenant(admin_engine, factory)
    for key in NON_CORE:
        await set_(factory, t, key, True)
    before = await _module_rows(admin_engine, t)

    # sales keluar dari paket: pos (dependennya) ikut mati walau masih diizinkan
    await set_plan(admin_engine, t, ("pos", "crm"))
    assert await enabled(factory, t) == {"base", "crm"}
    assert await enabled(factory, t, c1) == {"base", "crm"}
    async with scope(factory, t, commit=False) as s:
        svc = ModuleService(s, REG)
        assert [n.key for n in await svc.menu_for(PERMS)] == ["base.m", "crm.m"]
        assert await svc.states(c1) == (frozenset({"base", "crm"}),) * 2
    with pytest.raises(ModuleDependencyMissing):
        await set_(factory, t, "pos", True)  # diizinkan paket, tetapi sales tak aktif
    with pytest.raises(PlanLimitExceeded):
        await set_(factory, t, "sales", True)  # baris masih `enabled`, paket tetap menolak
    assert await _module_rows(admin_engine, t) == before

    await set_plan(admin_engine, t)
    assert await enabled(factory, t) == {"base", *NON_CORE}
    assert await _module_rows(admin_engine, t) == before


async def test_disable_outside_allowlist_is_allowed(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, c1, _ = await make_tenant(admin_engine, factory)
    await set_(factory, t, "sales", True)
    await set_(factory, t, "crm", True)
    await set_plan(admin_engine, t, ())
    await set_(factory, t, "crm", False, c1)
    await set_(factory, t, "sales", False)
    assert sorted(await _module_rows(admin_engine, t)) == [
        ("crm", False, 1),  # company c1
        ("crm", True, 1),  # level tenant
        ("sales", False, 2),
    ]


async def test_fail_closed_plan_allows_core_only(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    t, *_ = await make_tenant(admin_engine, factory, None)
    with pytest.raises(PlanLimitExceeded):
        await set_(factory, t, "crm", True)
    async with scope(factory, t) as s:  # baris lama (mis. sebelum paket hilang)
        await ModuleService(s, REG).rows.create(
            {"module_key": "crm", "company_id": None, "enabled": True}
        )
    assert await enabled(factory, t) == {"base"}
    async with scope(factory, t, commit=False) as s:
        assert [n.key for n in await ModuleService(s, REG).menu_for(PERMS)] == ["base.m"]
