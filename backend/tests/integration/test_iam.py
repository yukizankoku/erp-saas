"""Integrasi IAM (ADR 0008 bagian A) pada PostgreSQL nyata dengan RLS aktif (role `app_rls_test`).

Aplikasi uji = `create_app()` + router uji `/_t/*` (rute produksi bisnis belum ada). Konteks tenant
diperoleh dengan login normal lalu menerbitkan access token ber-`tid` untuk `sid` yang sama.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Annotated, Any
from uuid import UUID

import httpx
import pytest
from fastapi import APIRouter, Depends
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.adapters.mailer import MemoryMailer
from app.core.db import get_session
from app.core.iam.registry import registry
from app.core.ids import uuid7
from app.core.ports.providers import get_access_token_codec, get_mailer
from app.core.security.tokens import AccessTokenCodec
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.errors import (
    LastOwnerRequired,
    PermissionDenied,
    RecordNotFound,
    RecordReferenceInvalid,
    ScopeDenied,
)
from app.main import create_app
from app.modules.iam import services
from app.modules.iam.access import AccessContext, require_permission
from app.modules.iam.models import Membership
from app.modules.iam.provisioning import install_role_templates, provision_tenant
from app.modules.iam.services import ScopeSpec
from app.modules.iam.templates import TEMPLATES
from app.modules.org.repositories import WarehouseRepository
from app.modules.org.schemas import WarehouseCreate
from app.modules.org.services import CompanyService, WarehouseService
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import (
    PASSWORD,
    World,
    add_member,
    app_session,
    build_world,
    issue_tenant_token,
    new_user,
    tenant_headers,
    tenant_session,
)
from tests.integration.test_auth import _client, auth_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

Factory = async_sessionmaker[AsyncSession]
IAM_TABLES = (
    "iam_memberships",
    "iam_roles",
    "iam_membership_roles",
    "iam_membership_scopes",
    "iam_invitations",
)
EXPORT = "org.company.export"
VIEW = "org.company.view"
MEMBER_EDIT = "iam.member.edit"  # dicek ulang service di bawah kunci tenant (#260)
WH_VIEW, WH_CREATE = "org.warehouse.view", "org.warehouse.create"


@pytest.fixture(scope="session")
def iam_tables(database_url: str, auth_tables: None) -> Iterator[None]:  # noqa: F811
    """Hak role uji = hak `app_runtime` sejak migrasi 0033: tanpa DELETE (#408)."""

    async def setup() -> None:
        engine = create_async_engine(database_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(f"GRANT SELECT, INSERT, UPDATE ON {', '.join(IAM_TABLES)} "
                         f"TO {APP_TEST_ROLE}")
                )  # fmt: skip
        finally:
            await engine.dispose()

    asyncio.run(setup())
    yield


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None) -> Factory:
    return session_factory


Session = Annotated[AsyncSession, Depends(get_session)]


def _test_router() -> APIRouter:
    router = APIRouter(prefix="/_t")

    @router.get("/export")
    async def export(
        access: Annotated[AccessContext, Depends(require_permission(EXPORT))],
    ) -> dict[str, Any]:
        return {"tenant_id": str(access.tenant_id), "company_id": str(access.company_id)}

    @router.get("/company-required")
    async def company_required(
        access: Annotated[AccessContext, Depends(require_permission(VIEW, company="required"))],
    ) -> dict[str, Any]:
        return {"company_id": str(access.company_id)}

    @router.get("/company-none")
    async def company_none(
        access: Annotated[AccessContext, Depends(require_permission(VIEW, company="none"))],
    ) -> dict[str, Any]:
        return {"company_id": str(access.company_id)}

    @router.get("/warehouses")
    async def list_warehouses(
        _: Annotated[AccessContext, Depends(require_permission(WH_VIEW))], session: Session
    ) -> list[str]:
        page = await WarehouseRepository(session).list(page_size=200)
        return sorted(str(w.id) for w in page.items)

    @router.get("/warehouses/{warehouse_id}")
    async def get_warehouse(
        warehouse_id: UUID,
        _: Annotated[AccessContext, Depends(require_permission(WH_VIEW))],
        session: Session,
    ) -> str:
        return str((await WarehouseService(session).get(warehouse_id)).id)

    @router.post("/warehouses", status_code=201)
    async def create_warehouse(
        body: WarehouseCreate,
        _: Annotated[AccessContext, Depends(require_permission(WH_CREATE))],
        session: Session,
    ) -> str:
        warehouse = await WarehouseService(session).create(body)
        await session.commit()
        return str(warehouse.id)

    @router.get("/companies")
    async def list_companies(
        _: Annotated[AccessContext, Depends(require_permission(VIEW))], session: Session
    ) -> list[str]:
        return sorted(str(c.id) for c in (await CompanyService(session).list()).items)

    # Satu rute per kode terdaftar (Owner harus lolos semuanya).
    for code in sorted(registry.codes()):

        async def probe(_: Annotated[AccessContext, Depends(require_permission(code))]) -> str:
            return "ok"

        router.add_api_route(f"/perm/{code}", probe, methods=["GET"])
    return router


@pytest.fixture
async def app(factory: Factory) -> Any:
    application = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    application.dependency_overrides[get_session] = _session
    application.dependency_overrides[get_mailer] = lambda: MemoryMailer()
    application.dependency_overrides[get_access_token_codec] = lambda: AccessTokenCodec(
        "t" * 48, 900
    )
    application.include_router(_test_router())
    return application


@pytest.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(app, f"10.9.{uuid7().int % 250}.{uuid7().int % 250 + 1}") as c:
        yield c


@pytest.fixture
async def world(admin_engine: AsyncEngine, factory: Factory) -> World:
    return await build_world(admin_engine)


async def _headers(
    app: Any, client: httpx.AsyncClient, user_id: UUID, email: str, tenant_id: UUID, **extra: str
) -> dict[str, str]:
    return await tenant_headers(app, client, user_id, email, tenant_id, **extra)


def _code(response: httpx.Response) -> str:
    return str(response.json()["code"])


# ------------------------------------------------------------------ require_permission (§5)
async def test_no_token_is_401(client: httpx.AsyncClient) -> None:
    response = await client.get("/_t/export")
    assert response.status_code == 401 and _code(response) == "auth.unauthenticated"


async def test_token_without_tid_is_tenant_not_selected(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    _, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    token = login.json()["access_token"]  # login produksi belum membawa tid (#3B)
    response = await client.get("/_t/export", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403 and _code(response) == "tenant.not_selected"


async def test_export_requires_permission(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    no_export = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    with_export = await add_member(admin_engine, world.tenant_id, permissions=[VIEW, EXPORT])
    no_role = await add_member(admin_engine, world.tenant_id)
    for user_id, email, *_ in (no_export, no_role):
        h = await _headers(app, client, user_id, email, world.tenant_id)
        response = await client.get("/_t/export", headers=h)
        assert response.status_code == 403 and _code(response) == "permission.denied"
    user_id, email, *_ = with_export
    h = await _headers(app, client, user_id, email, world.tenant_id)
    response = await client.get("/_t/export", headers=h)
    assert response.status_code == 200, response.text
    assert response.json() == {"tenant_id": str(world.tenant_id), "company_id": "None"}


async def test_inactive_member_other_tenant_and_unknown_user_are_identical(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    other = await build_world(admin_engine)
    inactive = await add_member(
        admin_engine, world.tenant_id, permissions=[EXPORT], status="inactive"
    )
    member_of_other = await add_member(admin_engine, other.tenant_id, permissions=[EXPORT])
    outsider_id, outsider_email = await new_user(admin_engine)
    cases = [
        (inactive[0], inactive[1], world.tenant_id),  # member nonaktif
        (member_of_other[0], member_of_other[1], world.tenant_id),  # member tenant lain
        (outsider_id, outsider_email, world.tenant_id),  # bukan member mana pun
        (outsider_id, outsider_email, uuid7()),  # tenant tidak ada
    ]
    bodies = set()
    for user_id, email, tenant_id in cases:
        h = await _headers(app, client, user_id, email, tenant_id)
        response = await client.get("/_t/export", headers=h)
        assert response.status_code == 403 and _code(response) == "tenant.access_denied"
        bodies.add(response.text)
    assert len(bodies) == 1  # pesan identik (tanpa oracle)


async def test_inactive_tenant_is_access_denied(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    h = await _headers(app, client, user_id, email, world.tenant_id)
    assert (await client.get("/_t/export", headers=h)).status_code == 200
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tenants SET status = 'suspended' WHERE id = :t"), {"t": world.tenant_id}
        )
    response = await client.get("/_t/export", headers=h)
    assert response.status_code == 403 and _code(response) == "tenant.access_denied"


async def test_status_change_and_role_change_apply_on_next_request(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, member_id, role_id = await add_member(
        admin_engine, world.tenant_id, permissions=[EXPORT]
    )
    h = await _headers(app, client, user_id, email, world.tenant_id)
    assert (await client.get("/_t/export", headers=h)).status_code == 200
    async with tenant_session(admin_engine, world.tenant_id) as session:
        await services.set_member_status(
            session, actor_id=None, membership_id=member_id, status="inactive"
        )
        await session.commit()
    assert _code(await client.get("/_t/export", headers=h)) == "tenant.access_denied"
    async with tenant_session(admin_engine, world.tenant_id) as session:
        await services.set_member_status(
            session, actor_id=None, membership_id=member_id, status="active"
        )
        assert role_id is not None
        await services.set_role_permissions(
            session, actor_id=None, role_id=role_id, permissions=[VIEW]
        )
        await session.commit()
    assert _code(await client.get("/_t/export", headers=h)) == "permission.denied"


async def test_stale_unregistered_codes_grant_nothing(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, _, role_id = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    async with admin_engine.begin() as conn:  # kode usang langsung di DB (modul dicabut)
        await conn.execute(
            text("UPDATE iam_roles SET permissions = array_append(permissions, 'old.menu.export') "
                 "WHERE id = :id"), {"id": role_id},
        )  # fmt: skip
    h = await _headers(app, client, user_id, email, world.tenant_id)
    assert (await client.get("/_t/companies", headers=h)).status_code == 200


# ------------------------------------------------------------------ X-Company-Id
async def test_company_header_validation_is_identical_for_all_failures(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[VIEW, EXPORT],
        scopes=[ScopeSpec(world.company_x)],
    )  # fmt: skip
    base = await _headers(app, client, user_id, email, world.tenant_id)
    foreign = await build_world(admin_engine)
    attempts = {
        "out_of_scope": str(world.company_y),
        "nonexistent": str(uuid7()),
        "bad_format": "bukan-uuid",
        "other_tenant": str(foreign.company_x),
    }
    texts = set()
    for value in attempts.values():
        response = await client.get("/_t/export", headers={**base, "X-Company-Id": value})
        assert response.status_code == 403 and _code(response) == "company.access_denied"
        texts.add(response.text)
    assert len(texts) == 1
    ok = await client.get("/_t/export", headers={**base, "X-Company-Id": str(world.company_x)})
    assert ok.status_code == 200 and ok.json()["company_id"] == str(world.company_x)


async def test_company_required_and_none_modes(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[VIEW], scopes=[ScopeSpec(world.company_x)]
    )
    base = await _headers(app, client, user_id, email, world.tenant_id)
    missing = await client.get("/_t/company-required", headers=base)
    assert missing.status_code == 400 and _code(missing) == "company.required"
    given = await client.get(
        "/_t/company-required", headers={**base, "X-Company-Id": str(world.company_x)}
    )
    assert given.status_code == 200
    # company="none" mengabaikan header (bahkan yang tidak valid).
    ignored = await client.get("/_t/company-none", headers={**base, "X-Company-Id": "sampah"})
    assert ignored.status_code == 200 and ignored.json() == {"company_id": "None"}


async def test_permission_is_checked_before_company(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    h = await _headers(app, client, user_id, email, world.tenant_id, **{"X-Company-Id": "x"})
    response = await client.get("/_t/export", headers=h)
    assert _code(response) == "permission.denied"  # bukan company.access_denied


async def test_all_scope_user_can_select_company_but_missing_company_is_denied(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[EXPORT], scope_all=True
    )
    h = await _headers(app, client, user_id, email, world.tenant_id)
    ok = await client.get("/_t/export", headers={**h, "X-Company-Id": str(world.company_y)})
    assert ok.status_code == 200
    ghost = await client.get("/_t/export", headers={**h, "X-Company-Id": str(uuid7())})
    assert ghost.status_code == 403 and _code(ghost) == "company.access_denied"


# ------------------------------------------------------------------ scope data (§6)
async def test_branch_a_user_cannot_see_or_create_in_branch_b(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[WH_VIEW, WH_CREATE],
        scopes=[ScopeSpec(world.company_x, branch_id=world.branch_a)],
    )  # fmt: skip
    h = await _headers(app, client, user_id, email, world.tenant_id)
    listed = await client.get("/_t/warehouses", headers=h)
    assert listed.json() == [str(world.wh_a)]  # tanpa gudang cabang B & gudang tanpa cabang
    assert (await client.get(f"/_t/warehouses/{world.wh_a}", headers=h)).status_code == 200
    for hidden in (world.wh_b, world.wh_x, uuid7()):
        response = await client.get(f"/_t/warehouses/{hidden}", headers=h)
        assert response.status_code == 404 and _code(response) == "record.not_found"
    body = {"company_id": str(world.company_x), "code": "NEW", "name": "Baru"}
    denied = await client.post(
        "/_t/warehouses", headers=h, json={**body, "branch_id": str(world.branch_b)}
    )
    assert denied.status_code == 403 and _code(denied) == "scope.denied", denied.text
    no_branch = await client.post("/_t/warehouses", headers=h, json=body)
    assert no_branch.status_code == 403 and _code(no_branch) == "scope.denied"
    other_company = await client.post(
        "/_t/warehouses", headers=h, json={**body, "company_id": str(world.company_y)}
    )
    assert other_company.status_code == 403 and _code(other_company) == "scope.denied"
    created = await client.post(
        "/_t/warehouses", headers=h, json={**body, "branch_id": str(world.branch_a)}
    )
    assert created.status_code == 201, created.text


async def test_scope_denied_is_identical_for_branch_that_does_not_exist(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[WH_CREATE],
        scopes=[ScopeSpec(world.company_x, branch_id=world.branch_a)],
    )  # fmt: skip
    h = await _headers(app, client, user_id, email, world.tenant_id)
    body = {"company_id": str(world.company_x), "code": "Z", "name": "Z"}
    real = await client.post(
        "/_t/warehouses", headers=h, json={**body, "branch_id": str(world.branch_b)}
    )
    fake = await client.post("/_t/warehouses", headers=h, json={**body, "branch_id": str(uuid7())})
    assert (real.status_code, real.text) == (fake.status_code, fake.text)


async def test_company_wide_scope_all_scope_and_empty_scope(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    perms = [WH_VIEW, VIEW]
    wide = await add_member(
        admin_engine, world.tenant_id, permissions=perms, scopes=[ScopeSpec(world.company_x)]
    )
    everything = await add_member(admin_engine, world.tenant_id, permissions=perms, scope_all=True)
    nothing = await add_member(admin_engine, world.tenant_id, permissions=perms)
    wh_only = await add_member(
        admin_engine, world.tenant_id, permissions=perms,
        scopes=[ScopeSpec(world.company_x, warehouse_id=world.wh_b)],
    )  # fmt: skip
    all_wh = sorted(str(x) for x in (world.wh_a, world.wh_b, world.wh_x))
    expected = {
        "wide": (wide, all_wh, [str(world.company_x)]),
        "everything": (
            everything,
            all_wh,
            sorted(str(c) for c in (world.company_x, world.company_y)),
        ),
        "nothing": (nothing, [], []),  # tanpa baris scope & scope_all=false → nol baris
        "wh_only": (wh_only, [str(world.wh_b)], [str(world.company_x)]),
    }
    for name, ((user_id, email, *_), warehouses, companies) in expected.items():
        h = await _headers(app, client, user_id, email, world.tenant_id)
        assert (await client.get("/_t/warehouses", headers=h)).json() == warehouses, name
        assert (await client.get("/_t/companies", headers=h)).json() == companies, name


async def test_active_company_header_narrows_lists_but_company_list_stays(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[WH_VIEW, VIEW], scope_all=True
    )
    async with tenant_session(admin_engine, world.tenant_id) as session:
        other_wh = await WarehouseService(session).create(
            WarehouseCreate(company_id=world.company_y, code="WY", name="WY")
        )
        other_wh_id = other_wh.id
        await session.commit()
    h = await _headers(app, client, user_id, email, world.tenant_id)
    only_y = {**h, "X-Company-Id": str(world.company_y)}
    assert (await client.get("/_t/warehouses", headers=only_y)).json() == [str(other_wh_id)]
    assert len((await client.get("/_t/companies", headers=only_y)).json()) == 2  # daftar pilihan


async def test_repository_without_scope_in_context_is_unrestricted_system_code(
    world: World, admin_engine: AsyncEngine
) -> None:
    async with AsyncSession(admin_engine) as session:
        with tenant_context(world.tenant_id):  # scope=None = kode sistem/job
            assert len((await WarehouseRepository(session).list()).items) == 3
        with tenant_context(world.tenant_id, scope=DataScope()):  # scope kosong = nol
            assert (await WarehouseRepository(session).list()).items == []


async def test_scoped_update_and_soft_delete_respect_scope(
    world: World, admin_engine: AsyncEngine
) -> None:
    scope = DataScope.from_rows([(world.company_x, world.branch_a, None)])
    async with AsyncSession(admin_engine) as session:
        with tenant_context(world.tenant_id, scope=scope):
            repo = WarehouseRepository(session)
            with pytest.raises(RecordNotFound):
                await repo.update(world.wh_b, {"name": "x"}, expected_version=1)
            with pytest.raises(RecordNotFound):
                await repo.soft_delete(world.wh_b, expected_version=1)
            with pytest.raises(ScopeDenied):  # pindah gudang A ke cabang B
                await repo.update(world.wh_a, {"branch_id": world.branch_b}, expected_version=1)
            updated = await repo.update(world.wh_a, {"name": "ok"}, expected_version=1)
            assert updated.name == "ok"
        await session.rollback()


# ------------------------------------------------------------------ provisioning & template (§8)
async def test_provision_tenant_installs_ten_templates_and_owner(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    async with tenant_session(admin_engine, world.tenant_id) as session:
        roles = await services.RoleRepository(session).templates()
        assert set(roles) == {t.key for t in TEMPLATES} and len(roles) == 10
        assert roles["owner"].grants_all and roles["owner"].permissions == []
        assert set(roles["admin"].permissions) == {
            c for c in registry.codes() if not c.endswith(".purge")
        }  # admin tanpa aksi purge
        assert roles["employee"].permissions == sorted(registry.expand("org.*.view"))
        again = await install_role_templates(session)  # idempoten
        assert {k: r.id for k, r in again.items()} == {k: r.id for k, r in roles.items()}
        members = await session.scalars(services.MembershipRepository(session).select())
        [owner] = members.all()
        assert owner.user_id == world.owner_id and owner.scope_all and owner.status == "active"
    async with admin_engine.connect() as conn:
        event = (
            await conn.execute(
                text("SELECT user_id, details FROM security_events "
                     "WHERE event_type = 'iam.tenant_provisioned' AND details->>'tenant_id' = :t"),
                {"t": str(world.tenant_id)},
            )
        ).one()  # fmt: skip
    assert event[0] == world.owner_id and event[1]["roles"] == 10
    # Owner lolos SEMUA permission terdaftar (termasuk modul yang ditambahkan kelak).
    async with admin_engine.connect() as conn:
        email = await conn.scalar(
            text("SELECT email FROM users WHERE id = :u"), {"u": world.owner_id}
        )
    h = await _headers(app, client, world.owner_id, email, world.tenant_id)
    for code in sorted(registry.codes()):
        assert (await client.get(f"/_t/perm/{code}", headers=h)).status_code == 200, code


async def test_provision_without_owner_creates_roles_only(admin_engine: AsyncEngine) -> None:
    async with AsyncSession(admin_engine) as session:
        tenant = await provision_tenant(session, name="Kosong", slug=f"k-{uuid7().hex}")
        with tenant_context(tenant.id):
            assert len(await services.RoleRepository(session).templates()) == 10
            assert (await services.MembershipRepository(session).list()).items == []
        await session.commit()


async def test_template_role_constraints(world: World, admin_engine: AsyncEngine) -> None:
    async with tenant_session(admin_engine, world.tenant_id) as session:
        repo = services.RoleRepository(session)
        with pytest.raises(IntegrityError):  # template_key unik per tenant
            await repo.create({"name": "Dup", "template_key": "owner", "grants_all": True})
        await session.rollback()
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(IntegrityError):  # nama unik tanpa peduli huruf besar
            await services.RoleRepository(session).create({"name": "OWNER"})
        await session.rollback()
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(IntegrityError):  # grants_all hanya untuk template owner
            await services.RoleRepository(session).create({"name": "Sakti", "grants_all": True})
        await session.rollback()


# ------------------------------------------------------------------ audit (§9)
async def _events(admin: AsyncEngine, tenant_id: UUID, kind: str) -> list[dict[str, Any]]:
    async with admin.connect() as conn:
        rows = await conn.execute(
            text("SELECT user_id, details FROM security_events WHERE event_type = :k "
                 "AND details->>'tenant_id' = :t ORDER BY occurred_at, id"),
            {"k": kind, "t": str(tenant_id)},
        )  # fmt: skip
        return [{"user_id": r[0], **r[1]} for r in rows]


async def test_iam_services_write_security_events_with_diff(
    world: World, admin_engine: AsyncEngine
) -> None:
    actor = world.owner_id
    _, _, member_id, role_id = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    other_role = (await add_member(admin_engine, world.tenant_id, permissions=[EXPORT]))[3]
    assert role_id is not None and other_role is not None
    async with tenant_session(admin_engine, world.tenant_id) as session:
        await services.set_role_permissions(
            session, actor_id=actor, role_id=role_id, permissions=[VIEW, EXPORT, "org.branch.view"]
        )
        await services.set_role_permissions(
            session, actor_id=actor, role_id=role_id, permissions=[EXPORT, "org.branch.view"]
        )
        with pytest.raises(ValueError):
            await services.set_role_permissions(
                session, actor_id=actor, role_id=role_id, permissions=["ghost.menu.view"]
            )
        await services.assign_roles(
            session, actor_id=actor, membership_id=member_id, role_ids=[other_role]
        )
        await services.set_scopes(
            session, actor_id=actor, membership_id=member_id,
            scopes=[ScopeSpec(world.company_x, branch_id=world.branch_a)],
        )  # fmt: skip
        await services.set_scopes(
            session, actor_id=actor, membership_id=member_id,
            scopes=[ScopeSpec(world.company_y)], scope_all=True,
        )  # fmt: skip
        await services.set_member_status(
            session, actor_id=actor, membership_id=member_id, status="inactive"
        )
        await services.set_member_status(  # tanpa perubahan = tanpa event
            session, actor_id=actor, membership_id=member_id, status="inactive"
        )
        await session.commit()
    t = world.tenant_id
    perms = await _events(admin_engine, t, "iam.role.permissions_changed")
    changed = [e for e in perms if e["role_id"] == str(role_id)]
    assert [(e["added"], e["removed"]) for e in changed] == [
        (["org.branch.view", EXPORT], []),
        ([], [VIEW]),
    ]
    assert all(e["user_id"] == actor for e in changed)
    [roles_evt] = [
        e for e in await _events(admin_engine, t, "iam.member.roles_changed")
        if e["membership_id"] == str(member_id)
    ]  # fmt: skip
    assert roles_evt["added_role_ids"] == [str(other_role)]
    assert roles_evt["removed_role_ids"] == [str(role_id)]
    scopes_evts = [
        e for e in await _events(admin_engine, t, "iam.member.scopes_changed")
        if e["membership_id"] == str(member_id)
    ]  # fmt: skip
    assert len(scopes_evts) == 2
    assert scopes_evts[0]["before"] == {"scope_all": False, "scopes": []}
    assert scopes_evts[0]["after"]["scopes"] == [[str(world.company_x), str(world.branch_a), None]]
    assert scopes_evts[1]["before"] == scopes_evts[0]["after"]
    assert scopes_evts[1]["after"] == {
        "scope_all": True,
        "scopes": [[str(world.company_y), None, None]],
    }
    [status_evt] = [
        e for e in await _events(admin_engine, t, "iam.member.status_changed")
        if e["membership_id"] == str(member_id)
    ]  # fmt: skip
    assert (status_evt["from"], status_evt["to"]) == ("active", "inactive")


async def test_set_scopes_rejects_branch_from_another_company(
    world: World, admin_engine: AsyncEngine
) -> None:
    _, _, member_id, _ = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(RecordReferenceInvalid):
            await services.set_scopes(
                session, actor_id=None, membership_id=member_id,
                scopes=[ScopeSpec(world.company_y, branch_id=world.branch_a)],
            )  # fmt: skip
        await session.rollback()


# ------------------------------------------------------------------ RLS & isolasi tenant tabel baru
async def test_iam_tables_are_isolated_per_tenant_under_rls(
    factory: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    other = await build_world(admin_engine)
    for table in IAM_TABLES:
        async with app_session(factory, world.tenant_id) as session:
            await session.connection()
            tenants = set(
                await session.scalars(text(f"SELECT DISTINCT tenant_id FROM {table}"))  # noqa: S608
            )
            assert tenants <= {world.tenant_id}, table
        async with factory() as session:  # tanpa konteks → nol baris (fail-closed)
            assert (await session.scalar(text(f"SELECT count(*) FROM {table}"))) == 0  # noqa: S608
    async with app_session(factory, world.tenant_id) as session:
        repo = services.RoleRepository(session)
        assert {r.tenant_id for r in (await repo.list(page_size=200)).items} == {world.tenant_id}
        # INSERT dengan tenant_id tenant lain ditolak RLS (WITH CHECK).
        with pytest.raises(DBAPIError):
            await session.execute(
                text("INSERT INTO iam_roles (id, tenant_id, name) VALUES (:i, :t, 'bocor')"),
                {"i": uuid7(), "t": other.tenant_id},
            )
        await session.rollback()


async def test_membership_cannot_reference_other_tenants_role(
    world: World, admin_engine: AsyncEngine
) -> None:
    other = await build_world(admin_engine)
    async with tenant_session(admin_engine, other.tenant_id) as session:
        foreign_role = (await services.RoleRepository(session).templates())["employee"].id
    _, _, member_id, _ = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(RecordReferenceInvalid):
            await services.assign_roles(
                session, actor_id=None, membership_id=member_id, role_ids=[foreign_role]
            )
        await session.rollback()
    assert issue_tenant_token  # helper tersedia untuk test lain


# ------------------------------------------------------------------ guard service (§9)
async def _owner_role_id(admin: AsyncEngine, tenant_id: UUID) -> UUID:
    async with tenant_session(admin, tenant_id) as session:
        return (await services.RoleRepository(session).templates())["owner"].id


async def test_role_guards_template_key_and_grants_all(
    world: World, admin_engine: AsyncEngine
) -> None:
    owner_role = await _owner_role_id(admin_engine, world.tenant_id)
    async with tenant_session(admin_engine, world.tenant_id) as session:
        for kwargs in ({"template_key": "owner"}, {"template_key": "x"}, {"grants_all": True}):
            with pytest.raises(PermissionDenied):
                await services.create_role(session, actor_id=None, name="Kustom", **kwargs)
        role = await services.create_role(session, actor_id=None, name="Kustom", permissions=[VIEW])
        with pytest.raises(PermissionDenied):
            await services.update_role(
                session, actor_id=None, role_id=role.id, values={"grants_all": True}
            )
        with pytest.raises(PermissionDenied):
            await services.update_role(
                session, actor_id=None, role_id=role.id, values={"template_key": "owner"}
            )
        with pytest.raises(PermissionDenied):  # template Owner: key/grants_all tak bisa dilepas
            await services.update_role(
                session, actor_id=None, role_id=owner_role, values={"grants_all": False}
            )
        renamed = await services.update_role(
            session, actor_id=None, role_id=role.id, values={"name": "Baru"}
        )
        assert renamed.name == "Baru" and not renamed.grants_all and renamed.template_key is None
        await session.rollback()


async def test_last_owner_cannot_be_removed_or_deactivated(
    world: World, admin_engine: AsyncEngine
) -> None:
    owner_role = await _owner_role_id(admin_engine, world.tenant_id)
    async with tenant_session(admin_engine, world.tenant_id) as session:
        owner_member = (await services.MembershipRepository(session).list()).items[0].id
        with pytest.raises(LastOwnerRequired):
            await services.assign_roles(
                session, actor_id=None, membership_id=owner_member, role_ids=[]
            )
        with pytest.raises(LastOwnerRequired):
            await services.set_member_status(
                session, actor_id=None, membership_id=owner_member, status="inactive"
            )
        await session.rollback()
    # Dengan Owner kedua, Owner pertama boleh dicopot.
    _, _, second, _ = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    async with tenant_session(admin_engine, world.tenant_id) as session:
        await services.assign_roles(
            session, actor_id=None, membership_id=second, role_ids=[owner_role]
        )
        await services.assign_roles(session, actor_id=None, membership_id=owner_member, role_ids=[])
        await session.rollback()


async def test_member_cannot_change_own_roles_or_scopes(
    world: World, admin_engine: AsyncEngine
) -> None:
    user_id, _, member_id, role_id = await add_member(
        admin_engine, world.tenant_id, permissions=[VIEW]
    )
    assert role_id
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(PermissionDenied):
            await services.assign_roles(
                session, actor_id=user_id, membership_id=member_id, role_ids=[]
            )
        with pytest.raises(PermissionDenied):
            await services.set_scopes(
                session, actor_id=user_id, membership_id=member_id, scopes=[], scope_all=True
            )
        await session.rollback()


async def test_only_owner_can_assign_owner_role(world: World, admin_engine: AsyncEngine) -> None:
    owner_role = await _owner_role_id(admin_engine, world.tenant_id)
    admin_user, _, _, _ = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    _, _, target, _ = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(PermissionDenied):  # aktor non-Owner
            await services.assign_roles(
                session, actor_id=admin_user, membership_id=target, role_ids=[owner_role]
            )
        await services.assign_roles(  # aktor Owner (owner_id dari provisioning)
            session, actor_id=world.owner_id, membership_id=target, role_ids=[owner_role]
        )
        await session.rollback()


async def test_non_owner_grants_only_permissions_they_hold(
    world: World, admin_engine: AsyncEngine
) -> None:
    """Keputusan PO 4 Des 2026 (ADR 0008 §9): aktor non-Owner tidak bisa memberi permission yang
    tidak ia pegang — lewat assign_roles, create_role, maupun set_role_permissions."""
    branch_view = "org.branch.view"
    held = [VIEW, EXPORT, "iam.role.create", "iam.role.edit"]
    manager, _, _, _ = await add_member(admin_engine, world.tenant_id, permissions=held)
    idle, _, _, _ = await add_member(
        admin_engine, world.tenant_id, permissions=held, status="inactive"
    )
    _, _, target, _ = await add_member(admin_engine, world.tenant_id)
    narrow = (await add_member(admin_engine, world.tenant_id, permissions=[VIEW]))[3]
    broad = (await add_member(admin_engine, world.tenant_id, permissions=[VIEW, branch_view]))[3]
    assert narrow is not None and broad is not None
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(PermissionDenied):  # role lebih luas dari aktor
            await services.assign_roles(
                session, actor_id=manager, membership_id=target, role_ids=[narrow, broad]
            )
        with pytest.raises(PermissionDenied):  # membership aktor tidak aktif = tanpa permission
            await services.assign_roles(
                session, actor_id=idle, membership_id=target, role_ids=[narrow]
            )
        await services.assign_roles(
            session, actor_id=manager, membership_id=target, role_ids=[narrow]
        )
        with pytest.raises(PermissionDenied):
            await services.create_role(
                session, actor_id=manager, name="Luas", permissions=[VIEW, branch_view]
            )
        own = await services.create_role(
            session, actor_id=manager, name="Sempit", permissions=[EXPORT]
        )
        with pytest.raises(PermissionDenied):  # menambah permission yang tak dipegang
            await services.set_role_permissions(
                session, actor_id=manager, role_id=own.id, permissions=[EXPORT, branch_view]
            )
        # Mengurangi tetap boleh, walau role memuat permission di luar aktor.
        await services.set_role_permissions(
            session, actor_id=manager, role_id=broad, permissions=[VIEW]
        )
        # Owner (grants_all) tidak dibatasi.
        await services.assign_roles(
            session, actor_id=world.owner_id, membership_id=target, role_ids=[narrow, own.id]
        )
        await services.create_role(
            session, actor_id=world.owner_id, name="Owner-made", permissions=[branch_view]
        )
        await session.rollback()


async def test_scoped_write_requires_every_dimension(
    world: World, admin_engine: AsyncEngine
) -> None:
    only_w = DataScope.from_rows([(world.company_x, None, world.wh_a)])
    branch_b1 = DataScope.from_rows([(world.company_x, world.branch_a, None)])
    async with AsyncSession(admin_engine) as session:
        with (
            tenant_context(world.tenant_id, scope=only_w),
            pytest.raises(ScopeDenied),  # pindah gudang ke cabang di luar scope
        ):
            await WarehouseRepository(session).update(
                world.wh_a, {"branch_id": world.branch_b}, expected_version=1
            )
        with (
            tenant_context(world.tenant_id, scope=branch_b1),
            pytest.raises(ScopeDenied),  # gudang cabang lain (id wh_b) ke cabang A
        ):
            await WarehouseRepository(session).create(
                {"company_id": world.company_x, "branch_id": world.branch_b, "code": "Q",
                 "name": "Q"}
            )  # fmt: skip
        await session.rollback()


# ------------------------------------------------------------------ TOCTOU guard aktor (#72)
async def test_actor_guard_reads_permissions_with_for_share(
    factory: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    """Query permission aktor memakai FOR SHARE (membership & penugasan role), di bawah RLS."""
    actor, _, _, _ = await add_member(admin_engine, world.tenant_id, permissions=[VIEW])
    statements: list[str] = []

    def capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    async with app_session(factory, world.tenant_id) as session:
        await session.connection()
        event.listen(session.sync_session.get_bind(), "before_cursor_execute", capture)
        try:
            await services._guard_within_actor(session, actor, [VIEW])
        finally:
            event.remove(session.sync_session.get_bind(), "before_cursor_execute", capture)
        await session.rollback()
    locking = [s for s in statements if "FOR SHARE" in s]
    assert len(locking) == 1
    assert "iam_memberships" in locking[0] and "iam_membership_roles" in locking[0]


@pytest.mark.parametrize(
    "revocation",
    [
        "UPDATE iam_memberships SET status = 'inactive' WHERE id = :m",
        "UPDATE iam_membership_roles SET deleted_at = now() WHERE membership_id = :m",
        "UPDATE iam_roles SET permissions = '{}' WHERE id = :r",
        "UPDATE iam_roles SET deleted_at = now() WHERE id = :r",
    ],
)
async def test_actor_guard_blocks_concurrent_revocation_until_transaction_ends(
    revocation: str, factory: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    """Selama guard berjalan, pencabutan membership/penugasan/role aktor menunggu."""
    actor, _, member_id, role_id = await add_member(
        admin_engine, world.tenant_id, permissions=[VIEW]
    )
    params = {"m": member_id, "r": role_id}
    async with app_session(factory, world.tenant_id) as guard_session:
        await services._guard_within_actor(guard_session, actor, [VIEW])
        async with tenant_session(admin_engine, world.tenant_id) as other:
            await other.execute(text("SET LOCAL lock_timeout = '300ms'"))
            with pytest.raises(DBAPIError, match="lock timeout"):
                await other.execute(text(revocation), params)
            await other.rollback()
        await guard_session.rollback()
        async with tenant_session(admin_engine, world.tenant_id) as other:  # lock sudah lepas
            await other.execute(text(revocation), params)
            await other.rollback()


async def test_two_actors_editing_same_role_do_not_deadlock(
    factory: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    """Target dikunci FOR UPDATE sebelum guard: dua aktor pemegang role R tidak deadlock (40P01)."""
    branch_view = "org.branch.view"
    perms = [VIEW, EXPORT, branch_view, "iam.role.edit"]
    a, _, a_member, a_role = await add_member(admin_engine, world.tenant_id, permissions=perms)
    b, _, b_member, b_role = await add_member(admin_engine, world.tenant_id, permissions=perms)
    shared = (await add_member(admin_engine, world.tenant_id, permissions=[VIEW]))[3]
    assert shared is not None
    async with tenant_session(admin_engine, world.tenant_id) as session:
        for member, own in ((a_member, a_role), (b_member, b_role)):  # + role bersama
            assert own is not None
            await services.assign_roles(
                session, actor_id=None, membership_id=member, role_ids=[own, shared]
            )
        await session.commit()

    async def edit(actor: UUID, codes: list[str]) -> None:
        async with app_session(factory, world.tenant_id) as session:
            await services.set_role_permissions(
                session, actor_id=actor, role_id=shared, permissions=codes
            )
            await asyncio.sleep(0.2)  # tahan lock supaya yang lain benar-benar bersaing
            await session.commit()

    await asyncio.gather(edit(a, [VIEW, EXPORT]), edit(b, [VIEW, branch_view]))


@pytest.mark.parametrize("first", ["permissions", "assign"])
async def test_role_grant_and_role_permission_change_are_serialized(
    first: str,
    factory: Factory,
    world: World,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#201: A (scope company X) menambah izin ke role R, B (scope_all, tanpa izin itu) memberi R ke
    member company Y. Masing-masing lolos guard bila sendirian; berjalan bersamaan dulu sama-sama
    commit (member Y mendapat izin yang tak dipegang B, lewat perubahan oleh A di luar scope-nya).
    Kini transaksi kedua menunggu yang pertama lalu ditolak, apa pun urutannya."""
    x, tenant = world.company_x, world.tenant_id
    on_x = [ScopeSpec(x)]
    a = (
        await add_member(
            admin_engine, tenant, permissions=[VIEW, EXPORT, "iam.role.edit"], scopes=on_x
        )
    )[0]
    b = (await add_member(admin_engine, tenant, permissions=[VIEW], scope_all=True))[0]
    role = (await add_member(admin_engine, tenant, permissions=[VIEW], scopes=on_x))[3]
    target = (await add_member(admin_engine, tenant, scopes=[ScopeSpec(world.company_y)]))[2]
    assert role is not None

    # Tahan transaksi pertama tepat setelah guard-nya lolos, sebelum menulis.
    hook = "_guard_role_holders_within_actor" if first == "permissions" else "_guard_within_actor"
    real = getattr(services, hook)
    paused, resume = asyncio.Event(), asyncio.Event()
    calls = 0

    async def pausing(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        await real(*args, **kwargs)
        calls += 1
        if calls == 1:
            paused.set()
            await resume.wait()

    monkeypatch.setattr(services, hook, pausing)

    async def change_permissions() -> None:
        async with app_session(factory, tenant) as s:
            await services.set_role_permissions(
                s, actor_id=a, role_id=role, permissions=[VIEW, EXPORT]
            )
            await s.commit()

    async def grant_role() -> None:
        async with app_session(factory, tenant) as s:
            await services.assign_roles(s, actor_id=b, membership_id=target, role_ids=[role])
            await s.commit()

    one, two = (
        (change_permissions, grant_role)
        if first == "permissions"
        else (grant_role, change_permissions)
    )
    first_task = asyncio.create_task(one())
    try:
        await asyncio.wait_for(paused.wait(), 10)
        second_task = asyncio.create_task(two())
        done, _ = await asyncio.wait({second_task}, timeout=0.5)
        # Menunggu kunci per tenant, tidak membaca keadaan sebelum yang pertama commit.
        assert not done
    finally:
        resume.set()
    await first_task
    with pytest.raises(PermissionDenied):
        await second_task

    async with admin_engine.connect() as conn:
        perms = await conn.scalar(
            text("SELECT permissions FROM iam_roles WHERE id = :r"), {"r": role}
        )
        held = await conn.scalar(
            text(
                "SELECT count(*) FROM iam_membership_roles "
                "WHERE membership_id = :m AND role_id = :r AND deleted_at IS NULL"
            ),
            {"m": target, "r": role},
        )
    if first == "permissions":
        assert (sorted(perms), held) == (sorted([VIEW, EXPORT]), 0)
    else:
        assert (perms, held) == ([VIEW], 1)


async def test_authz_serialization_is_per_tenant(
    factory: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    """Kunci #201 per tenant: perubahan IAM tenant lain tidak menunggu."""
    other_tenant = (await build_world(admin_engine)).tenant_id
    member = (await add_member(admin_engine, other_tenant, permissions=[VIEW]))[2]
    async with app_session(factory, world.tenant_id) as holding:
        await services._serialize_authz_changes(holding)
        async with app_session(factory, other_tenant) as s:
            await s.execute(text("SET LOCAL lock_timeout = '300ms'"))
            await services.set_member_status(
                s, actor_id=None, membership_id=member, status="inactive"
            )
            await s.rollback()
        async with app_session(factory, world.tenant_id) as s:  # tenant sama: menunggu
            await s.execute(text("SET LOCAL lock_timeout = '300ms'"))
            with pytest.raises(DBAPIError, match="lock timeout"):
                await services._serialize_authz_changes(s)
            await s.rollback()
        await holding.rollback()


_AUTHZ_WRITERS = (
    "create_membership",
    "assign_roles",
    "set_scopes",
    "set_member_status",
    "set_role_permissions",
    "create_role",
    "update_role",
    "add_role",
    "edit_role",
    "delete_role",
    "replace_member_roles",
    "replace_member_scopes",
)


@pytest.mark.parametrize("writer", _AUTHZ_WRITERS)
async def test_every_iam_writer_waits_for_the_tenant_authz_lock(
    factory: Factory, world: World, admin_engine: AsyncEngine, writer: str
) -> None:
    """Semua penulis IAM mengambil kunci #201 lebih dulu: selama sesi lain memegangnya, penulis
    di tenant sama berhenti di kunci itu (lock timeout), sebelum guard atau kunci baris."""
    tenant = world.tenant_id
    user_id, _ = await new_user(admin_engine)
    _, _, member, role = await add_member(admin_engine, tenant, permissions=[VIEW])
    assert role is not None
    async with tenant_session(admin_engine, tenant) as s:  # hanya role tanpa pemegang bisa dihapus
        unused = (await services.create_role(s, actor_id=None, name="R271")).id
        await s.commit()
    calls = {
        "create_membership": lambda s: services.create_membership(s, user_id=user_id),
        "assign_roles": lambda s: services.assign_roles(
            s, actor_id=None, membership_id=member, role_ids=[]
        ),
        "set_scopes": lambda s: services.set_scopes(
            s, actor_id=None, membership_id=member, scopes=[ScopeSpec(world.company_x)]
        ),
        "set_member_status": lambda s: services.set_member_status(
            s, actor_id=None, membership_id=member, status="inactive"
        ),
        "set_role_permissions": lambda s: services.set_role_permissions(
            s, actor_id=None, role_id=role, permissions=[VIEW, EXPORT]
        ),
        "create_role": lambda s: services.create_role(s, actor_id=None, name="R201"),
        "update_role": lambda s: services.update_role(
            s, actor_id=None, role_id=role, values={"name": "R201"}
        ),
        "add_role": lambda s: services.add_role(s, actor_id=world.owner_id, name="R201"),
        "edit_role": lambda s: services.edit_role(
            s,
            actor_id=world.owner_id,
            role_id=role,
            values={"name": "R201"},
            expected_version=1,
        ),
        "delete_role": lambda s: services.delete_role(
            s, actor_id=world.owner_id, role_id=unused, expected_version=1
        ),
        "replace_member_roles": lambda s: services.replace_member_roles(
            s, actor_id=world.owner_id, membership_id=member, role_ids=[], expected_version=1
        ),
        "replace_member_scopes": lambda s: services.replace_member_scopes(
            s,
            actor_id=world.owner_id,
            membership_id=member,
            scope_all=False,
            scopes=[ScopeSpec(world.company_x)],
            expected_version=1,
        ),
    }
    assert set(calls) == set(_AUTHZ_WRITERS)
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    async with app_session(factory, tenant) as holding:
        await services._serialize_authz_changes(holding)
        async with app_session(factory, tenant) as s:
            await s.execute(text("SET LOCAL lock_timeout = '300ms'"))
            sync_conn = (await s.connection()).sync_connection
            event.listen(sync_conn, "before_cursor_execute", record)
            try:
                with pytest.raises(DBAPIError, match="lock timeout"):
                    await calls[writer](s)
            finally:
                event.remove(sync_conn, "before_cursor_execute", record)
            await s.rollback()
        await holding.rollback()
    # Berhenti di kunci advisory tanpa pernah membaca/mengunci tabel IAM lebih dulu.
    assert "pg_advisory_xact_lock" in statements[-1]
    assert not [q for q in statements if "iam_" in q]
    async with app_session(factory, tenant) as s:  # tanpa pemegang kunci: berhasil
        await calls[writer](s)
        await s.rollback()


async def test_authz_lock_bounds_wait_and_requires_read_committed(
    factory: Factory, world: World
) -> None:
    async with app_session(factory, world.tenant_id) as s:
        await services._serialize_authz_changes(s)
        assert await s.scalar(text("SHOW lock_timeout")) == services.AUTHZ_LOCK_TIMEOUT
        await s.rollback()
    async with app_session(factory, world.tenant_id) as s:  # batas pemanggil dipertahankan
        await s.execute(text("SET LOCAL lock_timeout = '250ms'"))
        await services._serialize_authz_changes(s)
        assert await s.scalar(text("SHOW lock_timeout")) == "250ms"
        await s.rollback()
    async with app_session(factory, world.tenant_id) as s:
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            await services._serialize_authz_changes(s)
        await s.rollback()


async def test_lock_target_refreshes_entity_loaded_earlier_in_transaction(
    factory: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    """Review #201: `get` setelah kunci target tidak boleh memakai salinan lama identity map."""
    member = (await add_member(admin_engine, world.tenant_id, permissions=[VIEW]))[2]
    async with app_session(factory, world.tenant_id) as s:
        stale = await s.get(Membership, member)
        assert stale is not None and stale.scope_all is False
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE iam_memberships SET scope_all = true WHERE id = :m"), {"m": member}
            )
        await services._lock_target(s, Membership, member)
        assert stale.scope_all is True
        await s.rollback()


async def test_deadlock_and_lock_timeout_map_to_409() -> None:
    from fastapi import FastAPI
    from sqlalchemy.exc import OperationalError

    from app.framework.errors import register_record_error_handlers

    class Orig(Exception):
        def __init__(self, sqlstate: str) -> None:
            self.sqlstate = sqlstate

    app = FastAPI()
    register_record_error_handlers(app)

    @app.get("/deadlock")
    async def deadlock() -> None:
        raise OperationalError("x", {}, Orig("40P01"))  # type: ignore[arg-type]

    @app.get("/timeout")
    async def timeout() -> None:
        raise OperationalError("x", {}, Orig("55P03"))  # type: ignore[arg-type]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        for path in ("/deadlock", "/timeout"):
            r = await c.get(path)
            assert r.status_code == 409 and r.json()["code"] == "record.version_conflict"


async def test_non_owner_grants_access_only_within_own_scope(
    world: World, admin_engine: AsyncEngine
) -> None:
    """#72 butir 4 (keputusan PO 26 Des 2026, ADR 0008 §9): memberi role atau menambah scope ke
    member hanya di dalam scope data aktor; Owner & aktor `scope_all` tidak dibatasi."""
    x, y, branch_a, branch_b = world.company_x, world.company_y, world.branch_a, world.branch_b
    tenant = world.tenant_id

    async def member(**kw: Any) -> UUID:
        return (await add_member(admin_engine, tenant, **kw))[2]

    async def actor(**kw: Any) -> UUID:
        return (await add_member(admin_engine, tenant, permissions=[VIEW], **kw))[0]

    on_x = await actor(scopes=[ScopeSpec(x)])
    on_branch_a = await actor(scopes=[ScopeSpec(x, branch_id=branch_a)])
    on_all = await actor(scope_all=True)
    role = (await add_member(admin_engine, tenant, permissions=[VIEW]))[3]
    assert role is not None
    t_all = await member(scope_all=True)
    t_x = await member(scopes=[ScopeSpec(x)])
    t_y = await member(scopes=[ScopeSpec(y)])
    t_branch_a = await member(scopes=[ScopeSpec(x, branch_id=branch_a)])
    t_branch_b = await member(scopes=[ScopeSpec(x, branch_id=branch_b)])

    async with tenant_session(admin_engine, tenant) as session:

        async def assign(actor_id: UUID, target: UUID) -> None:
            await services.assign_roles(
                session, actor_id=actor_id, membership_id=target, role_ids=[role]
            )

        for actor_id, target in (
            (on_x, t_all),  # target scope_all, aktor tidak
            (on_x, t_y),  # company lain
            (on_branch_a, t_x),  # company penuh > cabang aktor
            (on_branch_a, t_branch_b),  # cabang lain
        ):
            with pytest.raises(PermissionDenied):
                await assign(actor_id, target)
        await assign(on_x, t_x)
        await assign(on_x, t_branch_b)  # cabang di dalam company penuh aktor
        await assign(on_branch_a, t_branch_a)
        await assign(on_all, t_all)
        await assign(world.owner_id, t_y)

        async def scopes(actor_id: UUID, target: UUID, rows: list[ScopeSpec], **kw: Any) -> None:
            await services.set_scopes(
                session, actor_id=actor_id, membership_id=target, scopes=rows, **kw
            )

        with pytest.raises(PermissionDenied):  # menambah company di luar scope aktor
            await scopes(on_x, t_x, [ScopeSpec(x), ScopeSpec(y)])
        with pytest.raises(PermissionDenied):  # memberi scope_all
            await scopes(on_x, t_x, [ScopeSpec(x)], scope_all=True)
        with pytest.raises(PermissionDenied):
            await scopes(on_branch_a, t_branch_a, [ScopeSpec(x, branch_id=branch_a), ScopeSpec(x)])
        await scopes(
            on_x, t_branch_a, [ScopeSpec(x, branch_id=branch_a), ScopeSpec(x, branch_id=branch_b)]
        )
        with pytest.raises(PermissionDenied):  # mengurangi scope di luar aktor juga ditolak (#194)
            await scopes(on_branch_a, t_y, [])
        await scopes(on_all, t_x, [ScopeSpec(x)], scope_all=True)
        await session.rollback()


async def test_non_owner_changes_only_members_within_own_scope(
    world: World, admin_engine: AsyncEngine
) -> None:
    """#194 (keputusan PO 26 Des 2026): mengurangi role/scope, mencabut izin role, dan
    menonaktifkan member juga dibatasi scope aktor; Owner & aktor `scope_all` tidak dibatasi."""
    x, y, tenant = world.company_x, world.company_y, world.tenant_id

    async def member(**kw: Any) -> tuple[UUID, UUID]:
        _, _, membership, role = await add_member(admin_engine, tenant, permissions=[VIEW], **kw)
        assert role is not None
        return membership, role

    actor = [VIEW, MEMBER_EDIT, "iam.role.edit"]
    on_x = (await add_member(admin_engine, tenant, permissions=actor, scopes=[ScopeSpec(x)]))[0]
    on_branch_a = (
        await add_member(
            admin_engine,
            tenant,
            permissions=actor,
            scopes=[ScopeSpec(x, branch_id=world.branch_a)],
        )
    )[0]
    on_all = (await add_member(admin_engine, tenant, permissions=actor, scope_all=True))[0]
    t_x, r_x = await member(scopes=[ScopeSpec(x)])
    t_y, r_y = await member(scopes=[ScopeSpec(y)])
    t_mixed, _ = await member(scopes=[ScopeSpec(x), ScopeSpec(y)])
    t_all, _ = await member(scope_all=True)

    async with tenant_session(admin_engine, tenant) as session:

        async def roles(actor_id: UUID, target: UUID, role_ids: list[UUID]) -> None:
            await services.assign_roles(
                session, actor_id=actor_id, membership_id=target, role_ids=role_ids
            )

        async def scopes(actor_id: UUID, target: UUID, rows: list[ScopeSpec], **kw: Any) -> None:
            await services.set_scopes(
                session, actor_id=actor_id, membership_id=target, scopes=rows, **kw
            )

        async def status(actor_id: UUID, target: UUID, value: str) -> None:
            await services.set_member_status(
                session, actor_id=actor_id, membership_id=target, status=value
            )

        denied = [
            roles(on_x, t_y, []),  # melepas role member company lain
            roles(on_x, t_all, []),  # member scope_all
            scopes(on_x, t_y, []),  # mengurangi scope di luar aktor
            scopes(on_x, t_mixed, [ScopeSpec(x)]),  # sebagian scope target di luar aktor
            scopes(on_x, t_all, [ScopeSpec(x)], scope_all=False),  # mencabut scope_all
            status(on_x, t_y, "inactive"),  # menonaktifkan member company lain
            status(on_branch_a, t_x, "inactive"),  # company penuh > cabang aktor
            services.set_role_permissions(  # mencabut izin role yang dipegang member company lain
                session, actor_id=on_x, role_id=r_y, permissions=[]
            ),
        ]
        for attempt in denied:
            with pytest.raises(PermissionDenied):
                await attempt

        # No-op pun ditolak di luar scope: tidak jadi oracle status/role/scope member lain.
        for no_op in (
            scopes(on_x, t_y, [ScopeSpec(y)]),
            status(on_x, t_y, "active"),
            roles(on_x, t_y, [r_y]),
        ):
            with pytest.raises(PermissionDenied):
                await no_op
        # Kontrol positif: member di dalam scope aktor boleh dikurangi & dinonaktifkan.
        await services.set_role_permissions(session, actor_id=on_x, role_id=r_x, permissions=[])
        await roles(on_x, t_x, [])
        await scopes(on_x, t_x, [])
        await status(on_x, t_x, "inactive")
        # Aktor scope_all & Owner tidak dibatasi scope.
        await status(on_all, t_y, "inactive")
        await scopes(on_all, t_all, [ScopeSpec(x)], scope_all=False)
        await roles(world.owner_id, t_mixed, [])
        await session.rollback()


async def test_scope_guard_covers_reactivation_role_edits_and_new_members(
    world: World, admin_engine: AsyncEngine
) -> None:
    """Temuan review security #72: jalur lain yang memberi akses ikut dibatasi scope aktor."""
    x, y, tenant = world.company_x, world.company_y, world.tenant_id

    async def member(**kw: Any) -> tuple[UUID, UUID | None]:
        _, _, membership, role = await add_member(admin_engine, tenant, **kw)
        return membership, role

    on_x = (
        await add_member(
            admin_engine,
            tenant,
            permissions=[VIEW, EXPORT, MEMBER_EDIT, "iam.role.edit"],
            scopes=[ScopeSpec(x)],
        )
    )[0]
    on_wh_a = (
        await add_member(
            admin_engine, tenant, permissions=[VIEW], scopes=[ScopeSpec(x, warehouse_id=world.wh_a)]
        )
    )[0]
    on_branch_a = (
        await add_member(
            admin_engine,
            tenant,
            permissions=[VIEW],
            scopes=[ScopeSpec(x, branch_id=world.branch_a)],
        )
    )[0]
    idle_all = (
        await add_member(admin_engine, tenant, permissions=[], scope_all=True, status="inactive")
    )[0]
    empty_role = (await member(permissions=[]))[1]
    held_in_y = (await member(permissions=[VIEW], scopes=[ScopeSpec(y)]))[1]
    held_in_x = (await member(permissions=[VIEW], scopes=[ScopeSpec(x)]))[1]
    assert empty_role and held_in_y and held_in_x
    asleep_y = (await member(scopes=[ScopeSpec(y)], status="inactive"))[0]
    asleep_x = (await member(scopes=[ScopeSpec(x)], status="inactive"))[0]
    t_wh_a = (await member(scopes=[ScopeSpec(x, warehouse_id=world.wh_a)]))[0]
    t_wh_b = (await member(scopes=[ScopeSpec(x, warehouse_id=world.wh_b)]))[0]
    t_mixed = (await member(scopes=[ScopeSpec(x), ScopeSpec(y)]))[0]
    t_all = (await member(scope_all=True))[0]

    async with tenant_session(admin_engine, tenant) as session:

        async def assign(actor_id: UUID, target: UUID, role: UUID) -> None:
            await services.assign_roles(
                session, actor_id=actor_id, membership_id=target, role_ids=[role]
            )

        # Gudang: hanya gudang yang sama; cabang aktor tidak mencakup gudang di cabang itu.
        for actor_id, target in ((on_wh_a, t_wh_b), (on_branch_a, t_wh_a), (on_x, t_mixed)):
            with pytest.raises(PermissionDenied):
                await assign(actor_id, target, empty_role)
        await assign(on_wh_a, t_wh_a, empty_role)
        with pytest.raises(PermissionDenied):  # aktor scope_all tapi nonaktif = tanpa scope
            await assign(idle_all, t_all, empty_role)

        # Mengaktifkan ulang member = memberi akses lagi.
        with pytest.raises(PermissionDenied):
            await services.set_member_status(
                session, actor_id=on_x, membership_id=asleep_y, status="active"
            )
        await services.set_member_status(
            session, actor_id=on_x, membership_id=asleep_x, status="active"
        )

        # Menambah permission ke role = memberi hak ke semua pemegangnya.
        with pytest.raises(PermissionDenied):
            await services.set_role_permissions(
                session, actor_id=on_x, role_id=held_in_y, permissions=[VIEW, EXPORT]
            )
        await services.set_role_permissions(
            session, actor_id=on_x, role_id=held_in_x, permissions=[VIEW, EXPORT]
        )
        with pytest.raises(PermissionDenied):  # mencabut juga ditolak bila pemegang di luar (#194)
            await services.set_role_permissions(
                session, actor_id=on_x, role_id=held_in_y, permissions=[]
            )
        await services.set_role_permissions(
            session, actor_id=on_x, role_id=held_in_x, permissions=[VIEW]
        )

        # Jalur undangan (#65): membership baru oleh aktor.
        new_user_a, _ = await new_user(admin_engine)
        new_user_b, _ = await new_user(admin_engine)
        with pytest.raises(PermissionDenied):
            await services.create_membership(
                session, user_id=new_user_a, scope_all=True, role_ids=[held_in_x], actor_id=on_x
            )
        with pytest.raises(PermissionDenied):  # scope_all tanpa role pun ditolak
            await services.create_membership(
                session, user_id=new_user_a, scope_all=True, actor_id=on_x
            )
        member_b = await services.create_membership(
            session, user_id=new_user_b, role_ids=(r for r in [held_in_x]), actor_id=on_x
        )
        roles_b = await services.MembershipRoleRepository(session).for_membership(member_b.id)
        assert [r.role_id for r in roles_b] == [held_in_x]  # generator tidak hilang
        await session.rollback()
