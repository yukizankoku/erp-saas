# ruff: noqa: F811
"""Kuota hitungan paket (ADR 0020 §5, tugas lanjutan 5) pada PostgreSQL+RLS.

Company/cabang/gudang dicek di `TenantRepository.create` dan restore Recycle Bin (`__plan_quota__`);
kursi `max_users` di layanan IAM (member baru & aktifkan ulang). Fixture lain memakai paket tanpa
batas (`unlimited_plan`); di sini paket diatur eksplisit per test.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.ids import uuid7
from app.core.plans.catalog import LIMIT_KEYS
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.errors import PermissionDenied, PlanLimitExceeded
from app.framework.plan_quota import QUOTA_ATTR
from app.framework.record import BaseRecord
from app.framework.recycle import RecycleBinService, record_models
from app.modules.iam import services as iam
from app.modules.iam.provisioning import provision_tenant
from app.modules.org.models import Branch, Company, Warehouse
from app.modules.org.schemas import BranchCreate, CompanyCreate, WarehouseCreate
from app.modules.org.services import BranchService, CompanyService, WarehouseService
from tests.integration.iam_helpers import add_member, new_user
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_org import new_tenant, org_tables  # noqa: F401


@pytest.fixture
def factory(
    session_factory: Factory, org_tables: None, iam_tables: None, att_tables: None
) -> Factory:
    return session_factory


@asynccontextmanager
async def scope(
    factory: Factory, tenant: UUID, data_scope: DataScope | None = None
) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        with tenant_context(tenant, user_id=uuid7(), scope=data_scope or DataScope(all=True)):
            yield session
            await session.commit()


async def set_plan(admin: AsyncEngine, tenant: UUID, code: str, **overrides: int) -> None:
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenant_plans (tenant_id, plan_code, status, overrides) "
                "VALUES (:t, :c, 'active', CAST(:o AS jsonb)) ON CONFLICT (tenant_id) DO UPDATE "
                "SET plan_code = excluded.plan_code, status = 'active', trial_ends_at = NULL, "
                "overrides = excluded.overrides"
            ),
            {"t": tenant, "c": code, "o": json.dumps(overrides)},
        )


def _company(code: str) -> CompanyCreate:
    return CompanyCreate(code=code, legal_name=f"PT {code}")


async def _create_company(factory: Factory, tenant: UUID, code: str) -> UUID:
    async with scope(factory, tenant) as s:
        return (await CompanyService(s).create(_company(code))).id


def test_quota_models_declare_known_limit_keys() -> None:
    """Meta-test: `__plan_quota__` hanya kunci batas katalog, pada model ber-soft-delete; org
    memakai kunci yang diharapkan ADR 0020 §5."""
    declared = {
        name: getattr(model, QUOTA_ATTR)
        for name, model in record_models().items()
        if getattr(model, QUOTA_ATTR, None) is not None
    }
    assert declared == {
        "companies": "max_companies",
        "branches": "max_branches",
        "warehouses": "max_warehouses",
    }
    for name, key in declared.items():
        assert key in LIMIT_KEYS, name
        assert issubclass(record_models()[name], BaseRecord)
    for model in (Company, Branch, Warehouse):
        assert getattr(model, "__recyclable__", False)  # restore wajib lewat hook yang sama


async def test_trial_tenant_is_limited_and_owner_seat_is_counted(admin_engine: AsyncEngine) -> None:
    """Provisioning memasang trial sebelum Owner, jadi kursi Owner masuk batas trial."""
    owner, _ = await new_user(admin_engine)
    async with AsyncSession(admin_engine) as session:
        tenant = await provision_tenant(
            session, name="T", slug=f"t-{uuid7().hex}", owner_user_id=owner
        )
        with tenant_context(tenant.id, user_id=owner):
            await CompanyService(session).create(_company("A"))
            with pytest.raises(PlanLimitExceeded) as exc:
                await CompanyService(session).create(_company("B"))
            assert exc.value.details == {"key": "max_companies", "limit": 1, "current": 1}
            assert await iam.count_active_members(session) == 1
        await session.rollback()


async def test_company_quota_ignores_deleted_and_checks_restore(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = await new_tenant(admin_engine)
    await set_plan(admin_engine, tenant, "business", max_companies=1)
    first = await _create_company(factory, tenant, "A")
    with pytest.raises(PlanLimitExceeded) as exc:
        await _create_company(factory, tenant, "B")
    assert exc.value.status_code == 409 and exc.value.code == "plan.limit_exceeded"

    async with scope(factory, tenant) as s:  # yang di Recycle Bin tidak dihitung
        await CompanyService(s).soft_delete(first, expected_version=1)
    await _create_company(factory, tenant, "B")

    async with scope(factory, tenant) as s:  # restore = penambahan → dicek
        with pytest.raises(PlanLimitExceeded):
            await RecycleBinService.system(s).restore("companies", first)
    async with scope(factory, tenant) as s:
        row = await s.get(Company, first)
        assert row is not None and row.deleted_at is not None


async def test_branch_quota_counts_the_whole_tenant_not_the_callers_scope(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Batas per tenant: pengguna ber-scope company Y tetap terhitung cabang company X."""
    tenant = await new_tenant(admin_engine)
    await set_plan(admin_engine, tenant, "business", max_branches=1, max_warehouses=1)
    x = await _create_company(factory, tenant, "X")
    y = await _create_company(factory, tenant, "Y")
    async with scope(factory, tenant) as s:
        branch = await BranchService(s).create(BranchCreate(company_id=x, code="BX", name="X"))
        await WarehouseService(s).create(
            WarehouseCreate(company_id=x, branch_id=branch.id, code="WX", name="X")
        )
    only_y = DataScope.from_rows([(y, None, None)], scope_all=False)
    async with scope(factory, tenant, only_y) as s:
        with pytest.raises(PlanLimitExceeded) as exc:
            await BranchService(s).create(BranchCreate(company_id=y, code="BY", name="Y"))
        assert exc.value.details == {"key": "max_branches", "limit": 1, "current": 1}
        with pytest.raises(PlanLimitExceeded) as exc:
            await WarehouseService(s).create(
                WarehouseCreate(company_id=y, branch_id=None, code="WY", name="Y")
            )
        assert exc.value.details["key"] == "max_warehouses"


async def test_downgrade_keeps_existing_rows(factory: Factory, admin_engine: AsyncEngine) -> None:
    tenant = await new_tenant(admin_engine)
    a = await _create_company(factory, tenant, "A")
    b = await _create_company(factory, tenant, "B")
    await set_plan(admin_engine, tenant, "business", max_companies=1)
    async with scope(factory, tenant) as s:
        companies = CompanyService(s)
        assert {(await companies.get(a)).id, (await companies.get(b)).id} == {a, b}
        updated = await companies.update(a, _update_name("PT A2"), expected_version=1)
        assert updated.legal_name == "PT A2"  # ubah tetap boleh; hanya penambahan ditolak
        with pytest.raises(PlanLimitExceeded) as exc:
            await companies.create(_company("C"))
        assert exc.value.details == {"key": "max_companies", "limit": 1, "current": 2}


def _update_name(name: str) -> Any:
    from app.modules.org.schemas import CompanyUpdate

    return CompanyUpdate(legal_name=name)


async def test_parallel_creates_cannot_both_pass(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Kunci `plan-quota:<key>:<tenant>`: create kedua menunggu yang pertama, lalu ditolak."""
    tenant = await new_tenant(admin_engine)
    await set_plan(admin_engine, tenant, "business", max_companies=1)
    first_done = asyncio.Event()
    async with factory() as s1:
        with tenant_context(tenant, user_id=uuid7(), scope=DataScope(all=True)):
            await CompanyService(s1).create(_company("A"))  # memegang kunci, belum commit

            async def second() -> None:
                async with scope(factory, tenant) as s2:
                    await CompanyService(s2).create(_company("B"))

            task = asyncio.create_task(second())
            await asyncio.sleep(0.5)
            assert not task.done()  # menunggu kunci kuota
            await s1.commit()
            first_done.set()
    with pytest.raises(PlanLimitExceeded):
        await task
    assert first_done.is_set()


async def test_member_seats_count_new_and_reactivated_members(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = await new_tenant(admin_engine)
    await set_plan(admin_engine, tenant, "business", max_users=2)
    await add_member(admin_engine, tenant)
    member = (await add_member(admin_engine, tenant))[2]
    with pytest.raises(PlanLimitExceeded) as exc:
        await add_member(admin_engine, tenant)
    assert exc.value.details == {"key": "max_users", "limit": 2, "current": 2}

    async with scope(factory, tenant) as s:  # suspend membebaskan kursi (Keputusan PO 7)
        await iam.set_member_status(s, actor_id=None, membership_id=member, status="inactive")
    await add_member(admin_engine, tenant)
    async with scope(factory, tenant) as s:  # mengaktifkan ulang memakai kursi lagi
        with pytest.raises(PlanLimitExceeded):
            await iam.set_member_status(s, actor_id=None, membership_id=member, status="active")


async def test_tenant_without_plan_cannot_add_anything(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Fail-closed (ADR 0020 §4): tanpa baris paket semua batas 0."""
    tenant = await new_tenant(admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM tenant_plans WHERE tenant_id = :t"), {"t": tenant})
    with pytest.raises(PlanLimitExceeded) as exc:
        await _create_company(factory, tenant, "A")
    assert exc.value.details == {"key": "max_companies", "limit": 0, "current": 0}
    with pytest.raises(PlanLimitExceeded) as exc:
        await add_member(admin_engine, tenant)
    assert exc.value.details["key"] == "max_users"


async def test_counts_are_per_tenant(factory: Factory, admin_engine: AsyncEngine) -> None:
    a, b = await new_tenant(admin_engine), await new_tenant(admin_engine)
    for tenant in (a, b):
        await set_plan(admin_engine, tenant, "business", max_companies=1)
    await _create_company(factory, a, "A")
    await _create_company(factory, b, "B")  # company tenant A tidak ikut terhitung
    with pytest.raises(PlanLimitExceeded):
        await _create_company(factory, a, "A2")


async def test_unauthorised_actor_gets_permission_denied_not_the_plan_limit(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Guard IAM berjalan sebelum kuota: aktor tanpa hak tidak melihat batas/pemakaian paket."""
    tenant = await new_tenant(admin_engine)
    actor, *_ = await add_member(admin_engine, tenant, permissions=["org.company.view"])
    *_, wider_role = await add_member(admin_engine, tenant, permissions=["org.company.create"])
    assert wider_role is not None
    await set_plan(admin_engine, tenant, "business", max_users=2)  # penuh
    newcomer, _ = await new_user(admin_engine)
    async with factory() as s:
        with (
            tenant_context(tenant, user_id=actor, scope=DataScope(all=True)),
            pytest.raises(PermissionDenied),
        ):
            await iam.create_membership(s, user_id=newcomer, role_ids=[wider_role], actor_id=actor)


async def test_quota_check_requires_read_committed(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Pada REPEATABLE READ COUNT sesudah kunci bisa basi → ditolak (fail closed)."""
    tenant = await new_tenant(admin_engine)
    await set_plan(admin_engine, tenant, "business", max_companies=5)
    async with factory() as s:
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        with (
            tenant_context(tenant, user_id=uuid7(), scope=DataScope(all=True)),
            pytest.raises(RuntimeError, match="READ COMMITTED"),
        ):
            await CompanyService(s).create(_company("A"))
