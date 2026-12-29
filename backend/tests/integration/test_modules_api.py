# ruff: noqa: F811
"""API HTTP `/api/v1/modules/*` pada PostgreSQL+RLS: menu dinamis, daftar & aktivasi modul.

Registry uji (`REG`) memuat modul non-core karena semua modul bawaan berstatus core. Isolasi
lintas-tenant rute ber-permission juga diuji harness (`tests/isolation/specs.py`).
"""

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.adapters.mailer import MemoryMailer
from app.core.db import get_session
from app.core.ids import uuid7
from app.core.modules.manifest import MenuItem, ModuleManifest
from app.core.modules.registry import ModuleRegistry
from app.core.ports.providers import get_access_token_codec, get_mailer
from app.core.security.tokens import AccessTokenCodec
from app.main import create_app
from app.modules.enablement.controllers import get_module_registry
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.integration.test_auth import Factory, _client, auth_tables  # noqa: F401
from tests.integration.test_iam import client, iam_tables, world  # noqa: F401
from tests.integration.test_module_enablement import mod_tables, set_plan  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/modules"
CONFIGURE = "core.modules.configure"
VIEW = "core.modules.view"
SALES_V, POS_V, CRM_V = "org.branch.view", "org.warehouse.view", "org.company.view"


def _mf(key: str, *deps: str, core: bool = False, view: str) -> ModuleManifest:
    menu = (MenuItem(key=f"{key}.m", label=key, order=1, route=f"/{key}", permission=view),)
    return ModuleManifest(
        key=key, name=key, version="1", icon="i", core=core, depends_on=deps, menu=menu
    )


# base(core) <- sales <- pos ; crm (independen)
REG = ModuleRegistry(
    [
        _mf("base", core=True, view=VIEW),
        _mf("sales", "base", view=SALES_V),
        _mf("pos", "sales", view=POS_V),
        _mf("crm", view=CRM_V),
    ],
    is_view_permission=lambda c: c.endswith(".view"),
)
ALL_VIEWS = [VIEW, SALES_V, POS_V, CRM_V]


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None, mod_tables: None) -> Factory:
    return session_factory


@pytest.fixture(autouse=True)
async def planned(admin_engine: AsyncEngine, world: World) -> None:
    await set_plan(admin_engine, world.tenant_id)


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
    application.dependency_overrides[get_module_registry] = lambda: REG
    return application


async def _hdr(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World,
    perms: list[str] | None = None, *, scopes: list[ScopeSpec] | None = None, **extra: str,
) -> dict[str, str]:  # fmt: skip
    user_id, email, *_ = await add_member(
        admin, world.tenant_id, permissions=[CONFIGURE, *ALL_VIEWS] if perms is None else perms,
        scope_all=scopes is None, scopes=scopes,
    )  # fmt: skip
    return await tenant_headers(app, client, user_id, email, world.tenant_id, **extra)


def _code(r: httpx.Response) -> str:
    return str(r.json()["code"])


async def _put(
    client: httpx.AsyncClient,
    h: dict[str, str],
    key: str,
    enabled: bool,
    company: UUID | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {"enabled": enabled}
    if company is not None:
        body["company_id"] = str(company)
    return await client.put(f"{API}/{key}/enabled", json=body, headers=h)


async def _menu(client: httpx.AsyncClient, h: dict[str, str]) -> list[str]:
    r = await client.get(f"{API}/menu", headers=h)
    assert r.status_code == 200, r.text
    return [n["key"] for n in r.json()]


async def test_menu_hides_disabled_modules_and_items_without_view_permission(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    for key in ("sales", "pos", "crm"):
        assert (await _put(client, admin, key, key != "pos")).status_code == 200
    # pos nonaktif → tersembunyi walau user punya permission view-nya
    assert await _menu(client, admin) == ["base.m", "crm.m", "sales.m"]
    only_sales = await _hdr(app, client, admin_engine, world, [SALES_V, POS_V])
    assert await _menu(client, only_sales) == ["sales.m"]
    nothing = await _hdr(app, client, admin_engine, world, [])
    assert await _menu(client, nothing) == []  # anggota tanpa permission pun boleh memanggil
    node = (await client.get(f"{API}/menu", headers=only_sales)).json()[0]
    assert node == {
        "key": "sales.m", "label": "sales", "module": "sales", "icon": "i", "order": 1,
        "route": "/sales", "model": None, "children": [],
    }  # fmt: skip


async def test_menu_company_disabled_module_hidden_for_company_and_when_unscoped(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    assert (await _put(client, admin, "crm", True)).status_code == 200
    assert (await _put(client, admin, "crm", False, world.company_x)).status_code == 200
    on_x = {**admin, "X-Company-Id": str(world.company_x)}
    on_y = {**admin, "X-Company-Id": str(world.company_y)}
    assert "crm.m" not in await _menu(client, on_x)  # nonaktif di company aktif
    assert "crm.m" in await _menu(client, on_y)  # company lain tak terpengaruh
    assert "crm.m" not in await _menu(client, admin)  # tanpa company: fail-closed
    foreign = {**admin, "X-Company-Id": str(uuid7())}
    assert (await client.get(f"{API}/menu", headers=foreign)).status_code == 403


async def test_list_and_put_require_modules_permissions(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    assert (await client.get(API)).status_code == 401
    assert (await client.get(f"{API}/menu")).status_code == 401
    assert (await _put(client, {}, "crm", True)).status_code == 401
    other = await _hdr(app, client, admin_engine, world, [CRM_V, VIEW])
    denied = await _put(client, other, "crm", True)
    assert (denied.status_code, _code(denied)) == (403, "permission.denied")
    viewer = await _hdr(app, client, admin_engine, world, [VIEW])
    assert (await _put(client, viewer, "crm", True)).status_code == 403
    nobody = await _hdr(app, client, admin_engine, world, [CRM_V])
    assert (await client.get(API, headers=nobody)).status_code == 403
    configurer = await _hdr(app, client, admin_engine, world, [CONFIGURE])
    assert (await _put(client, configurer, "crm", True)).status_code == 200
    assert (await client.get(API, headers=configurer)).status_code == 403  # list butuh view
    assert (await client.get(API, headers=viewer)).status_code == 200


async def test_list_shows_tenant_and_company_state(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    await _put(client, admin, "crm", True)
    await _put(client, admin, "crm", False, world.company_x)
    rows = {r["key"]: r for r in (await client.get(API, headers=admin)).json()}
    assert list(rows) == ["base", "crm", "sales", "pos"]  # urut topologis stabil
    assert rows["base"]["core"] is True and rows["base"]["enabled"] is True
    assert rows["crm"]["enabled"] is True and rows["crm"]["company_enabled"] is None
    assert rows["pos"] | {"enabled": False} == rows["pos"] and rows["pos"]["depends_on"] == [
        "sales"
    ]
    on_x = {**admin, "X-Company-Id": str(world.company_x)}
    rows = {r["key"]: r for r in (await client.get(API, headers=on_x)).json()}
    assert (rows["crm"]["enabled"], rows["crm"]["company_enabled"]) == (True, False)
    assert rows["base"]["company_enabled"] is True


async def test_put_unknown_core_and_dependency_errors(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    unknown = await _put(client, admin, "ghost", True)
    assert (unknown.status_code, _code(unknown)) == (404, "module.unknown")
    core = await _put(client, admin, "base", False)
    assert (core.status_code, _code(core)) == (409, "module.core_immutable")
    missing = await _put(client, admin, "pos", True)  # sales belum aktif
    assert (missing.status_code, _code(missing)) == (409, "module.dependency_missing")
    assert (await _put(client, admin, "sales", True)).status_code == 200
    assert (await _put(client, admin, "pos", True)).status_code == 200
    in_use = await _put(client, admin, "sales", False)
    assert (in_use.status_code, _code(in_use)) == (409, "module.in_use")
    tenant_off = await _put(client, admin, "crm", True, world.company_x)
    assert (tenant_off.status_code, _code(tenant_off)) == (409, "module.tenant_required")
    bad = await client.put(f"{API}/crm/enabled", json={"enabled": "x"}, headers=admin)
    assert bad.status_code == 422


async def test_put_returns_state_is_idempotent_and_audited(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    r = await _put(client, admin, "crm", True)
    assert r.status_code == 200 and r.json()["enabled"] is True
    assert r.json()["company_enabled"] is None
    again = await _put(client, admin, "crm", True)
    assert again.status_code == 200 and again.json()["enabled"] is True
    off = await _put(client, admin, "crm", False, world.company_y)
    assert off.json()["enabled"] is True and off.json()["company_enabled"] is False
    async with admin_engine.connect() as conn:
        audited = await conn.scalar(
            text("SELECT count(*) FROM audit_log WHERE tenant_id = :t AND entity_type = :e"),
            {"t": world.tenant_id, "e": "tenant_modules"},
        )
    assert audited == 2  # tenant on + company off (no-op kedua tak menulis)


async def test_put_company_outside_data_scope_is_denied(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    await _put(client, admin, "crm", True)
    limited = await _hdr(
        app, client, admin_engine, world, [CONFIGURE, VIEW],
        scopes=[ScopeSpec(company_id=world.company_x)],
    )  # fmt: skip
    ok = await _put(client, limited, "crm", False, world.company_x)
    assert ok.status_code == 200
    denied = await _put(client, limited, "crm", False, world.company_y)
    assert (denied.status_code, _code(denied)) == (403, "company.access_denied")
    async with admin_engine.connect() as conn:
        n = await conn.scalar(
            text("SELECT count(*) FROM tenant_modules WHERE tenant_id = :t AND company_id = :c"),
            {"t": world.tenant_id, "c": world.company_y},
        )
    assert n == 0


async def test_menu_is_tenant_scoped_and_requires_membership(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    from tests.integration.iam_helpers import build_world

    other = await build_world(admin_engine)
    admin_a = await _hdr(app, client, admin_engine, world)
    admin_b = await _hdr(app, client, admin_engine, other)
    assert (await _put(client, admin_a, "crm", True)).status_code == 200
    assert "crm.m" in await _menu(client, admin_a)
    assert "crm.m" not in await _menu(client, admin_b)  # tenant B tak melihat aktivasi tenant A
    # token ber-tenant A milik user yang hanya anggota B → ditolak
    user_id, email, *_ = await add_member(admin_engine, other.tenant_id, permissions=ALL_VIEWS)
    forged = await tenant_headers(app, client, user_id, email, world.tenant_id)
    assert (await client.get(f"{API}/menu", headers=forged)).status_code == 403
    # company tenant A dari tenant B ditolak
    cross = {**admin_b, "X-Company-Id": str(world.company_x)}
    assert (await client.get(f"{API}/menu", headers=cross)).status_code == 403


async def test_put_write_scope_requires_scope_all_or_full_company(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    await _put(client, admin, "crm", True)
    company_scoped = await _hdr(
        app, client, admin_engine, world, [CONFIGURE],
        scopes=[ScopeSpec(company_id=world.company_x)],
    )  # fmt: skip
    tenant_level = await _put(client, company_scoped, "crm", False)
    assert (tenant_level.status_code, _code(tenant_level)) == (403, "scope.denied")
    branch_only = await _hdr(
        app, client, admin_engine, world, [CONFIGURE],
        scopes=[ScopeSpec(company_id=world.company_x, branch_id=world.branch_a)],
    )  # fmt: skip
    for h in (branch_only,):
        denied = await _put(client, h, "crm", False, world.company_x)
        assert (denied.status_code, _code(denied)) == (403, "company.access_denied")
    assert "crm" in {
        r["key"] for r in (await client.get(API, headers=admin)).json() if r["enabled"]
    }


async def test_put_missing_or_deleted_company_is_same_403_and_must_match_header(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    await _put(client, admin, "crm", True)
    missing = await _put(client, admin, "crm", False, uuid7())
    assert (missing.status_code, _code(missing)) == (403, "company.access_denied")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE companies SET deleted_at = now() WHERE id = :c"),
            {"c": world.company_y},
        )
    gone = await _put(client, admin, "crm", False, world.company_y)
    assert (gone.status_code, _code(gone)) == (403, "company.access_denied")
    on_x = {**admin, "X-Company-Id": str(world.company_x)}
    mismatch = await client.put(
        f"{API}/crm/enabled",
        json={"enabled": False, "company_id": str(world.company_y)},
        headers=on_x,
    )
    assert mismatch.status_code == 422
    same = await client.put(
        f"{API}/crm/enabled",
        json={"enabled": False, "company_id": str(world.company_x)},
        headers=on_x,
    )
    assert same.status_code == 200


async def test_modules_outside_plan_are_409_hidden_and_return_after_upgrade(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    assert (await _put(client, admin, "crm", True)).status_code == 200

    await set_plan(admin_engine, world.tenant_id, ("sales",))
    rows = {r["key"]: r for r in (await client.get(API, headers=admin)).json()}
    assert rows["crm"]["enabled"] is False
    assert await _menu(client, admin) == ["base.m"]
    blocked = await _put(client, admin, "crm", True)
    assert (blocked.status_code, _code(blocked)) == (409, "plan.limit_exceeded")
    assert blocked.json()["details"] == {
        "key": "modules", "module": "crm", "limit": 1, "current": 0,
    }  # fmt: skip

    await set_plan(admin_engine, world.tenant_id)
    assert await _menu(client, admin) == ["base.m", "crm.m"]
