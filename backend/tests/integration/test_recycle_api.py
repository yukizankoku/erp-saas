# ruff: noqa: F811
"""API HTTP `/api/v1/recycle-bin` (PostgreSQL+RLS): izin, scope, restore + audit, 404 seragam.

Isolasi lintas-tenant per rute diuji harness (`tests/isolation/specs.py`).
"""

from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.modules.iam.services import ScopeSpec
from app.modules.org.schemas import BranchCreate
from app.modules.org.services import BranchService
from tests.integration.iam_helpers import World, add_member, build_world, tenant_headers
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_iam import app, client, factory, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/recycle-bin"
VIEW = "core.recycle.view"
RESTORE = "core.recycle.restore"
PURGE = "core.recycle.purge"
ENTITY = ["org.branch.view", "org.branch.delete"]


async def _hdr(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World,
    perms: list[str], *, scopes: list[ScopeSpec] | None = None, **extra: str,
) -> dict[str, str]:  # fmt: skip
    user_id, email, *_ = await add_member(
        admin, world.tenant_id, permissions=perms, scope_all=scopes is None, scopes=scopes
    )
    return await tenant_headers(app, client, user_id, email, world.tenant_id, **extra)


async def _delete_branch(factory: Factory, world: World, branch_id: UUID) -> None:
    async with factory() as session:
        with tenant_context(world.tenant_id, user_id=world.owner_id, scope=DataScope(all=True)):
            service = BranchService(session)
            branch = await service.get(branch_id)
            await service.soft_delete(branch_id, expected_version=branch.version)
            await session.commit()


async def _new_branch(factory: Factory, world: World, company: UUID, code: str) -> UUID:
    async with factory() as session:
        with tenant_context(world.tenant_id, user_id=world.owner_id, scope=DataScope(all=True)):
            row = await BranchService(session).create(
                BranchCreate(company_id=company, code=code, name=f"Cabang {code}")
            )
            await session.commit()
            return row.id


async def _gone(factory: Factory, world: World, code: str, company: UUID | None = None) -> UUID:
    """Cabang baru (tanpa gudang) langsung dihapus."""
    branch_id = await _new_branch(factory, world, company or world.company_x, code)
    await _delete_branch(factory, world, branch_id)
    return branch_id


async def _actions(admin: AsyncEngine, entity_id: UUID) -> list[str]:
    async with admin.connect() as conn:
        rows = await conn.execute(
            text("SELECT action FROM audit_log WHERE entity_id = :i ORDER BY occurred_at, id"),
            {"i": entity_id},
        )
        return [r[0] for r in rows]


async def test_list_filters_scope_and_unknown_model(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    a = await _gone(factory, world, "ZA")
    b = await _gone(factory, world, "ZB")
    other = await build_world(admin_engine)  # tenant lain: tak boleh terlihat
    await _gone(factory, other, "ZO", other.company_x)

    full = await _hdr(app, client, admin_engine, world, [VIEW, *ENTITY])
    r = await client.get(API, headers=full)
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert {i["id"] for i in items} == {str(a), str(b)}
    row = next(i for i in items if i["id"] == str(a))
    assert row["model"] == "branches" and row["label"] == "ZA"
    assert row["company_id"] == str(world.company_x) and row["deleted_by"] == str(world.owner_id)

    filtered = await client.get(API, params={"model": "branches"}, headers=full)
    assert len(filtered.json()["items"]) == 2
    paged = await client.get(API, params={"model": "branches", "page_size": 1}, headers=full)
    assert paged.json()["has_more"] is True and len(paged.json()["items"]) == 1

    # Scope data: hanya cabang A.
    scoped = await _hdr(
        app, client, admin_engine, world, [VIEW, *ENTITY],
        scopes=[ScopeSpec(company_id=world.company_x, branch_id=a)],
    )  # fmt: skip
    got = {i["id"] for i in (await client.get(API, headers=scoped)).json()["items"]}
    assert got == {str(a)}

    for name in ("users", "nope"):
        unknown = await client.get(API, params={"model": name}, headers=full)
        assert (unknown.status_code, unknown.json()["code"]) == (404, "recycle.entity_unknown")


async def test_restore_success_audit_and_conflict(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    target = await _gone(factory, world, "ZR")
    h = await _hdr(app, client, admin_engine, world, [VIEW, RESTORE, *ENTITY])
    url = f"{API}/branches/{target}/restore"
    ok = await client.post(url, headers=h)
    assert ok.status_code == 200, ok.text
    assert ok.json()["restored"] == [{"model": "branches", "id": str(target)}]
    assert "restore" in await _actions(admin_engine, target)
    assert (await client.get(API, headers=h)).json()["items"] == []
    again = await client.post(url, headers=h)  # sudah aktif → 404
    assert (again.status_code, again.json()["code"]) == (404, "record.not_found")

    # Kode dipakai cabang aktif baru → 409, data tetap terhapus.
    await _delete_branch(factory, world, target)
    await _new_branch(factory, world, world.company_x, "ZR")
    conflict = await client.post(url, headers=h)
    assert (conflict.status_code, conflict.json()["code"]) == (409, "recycle.restore_conflict")
    assert len((await client.get(API, headers=h)).json()["items"]) == 1


async def test_restore_permissions_and_cross_tenant(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    target = await _gone(factory, world, "ZP")
    url = f"{API}/branches/{target}/restore"
    assert (await client.post(url)).status_code == 401
    view_only = await _hdr(app, client, admin_engine, world, [VIEW, *ENTITY])
    denied = await client.post(url, headers=view_only)
    assert (denied.status_code, denied.json()["code"]) == (403, "permission.denied")
    no_entity = await _hdr(app, client, admin_engine, world, [RESTORE, "org.branch.view"])
    assert (await client.post(url, headers=no_entity)).status_code == 403
    purge_denied = await client.delete(f"{API}/branches/{target}", headers=view_only)
    assert purge_denied.status_code == 403

    other = await build_world(admin_engine)
    foreign = await _hdr(app, client, admin_engine, other, [VIEW, RESTORE, PURGE, *ENTITY])
    for r in (
        await client.post(url, headers=foreign),
        await client.delete(f"{API}/branches/{target}", headers=foreign),
    ):
        assert (r.status_code, r.json()["code"]) == (404, "record.not_found")

    full = await _hdr(app, client, admin_engine, world, [VIEW, RESTORE, *ENTITY])
    for model in ("users", "nope"):
        r = await client.post(f"{API}/{model}/{target}/restore", headers=full)
        assert (r.status_code, r.json()["code"]) == (404, "recycle.entity_unknown")

    # Di luar scope data (cabang B saja) → 404 seragam.
    scoped = await _hdr(
        app, client, admin_engine, world, [VIEW, RESTORE, *ENTITY],
        scopes=[ScopeSpec(company_id=world.company_x, branch_id=world.branch_b)],
    )  # fmt: skip
    assert (await client.post(url, headers=scoped)).status_code == 404


async def test_company_restore_and_purge_need_full_company_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    """#241: terlihat lewat scope cabang belum tentu boleh dipulihkan; sama dengan aturan hapus."""
    company = world.company_y
    branch = await _new_branch(factory, world, company, "ZY")
    perms = [VIEW, RESTORE, PURGE, "org.company.view", "org.company.delete"]
    narrow = await _hdr(
        app, client, admin_engine, world, perms,
        scopes=[ScopeSpec(company_id=company, branch_id=branch)],
    )  # fmt: skip
    full = await _hdr(
        app, client, admin_engine, world, perms, scopes=[ScopeSpec(company_id=company)]
    )
    await _delete_branch(factory, world, branch)
    org = f"/api/v1/org/companies/{company}"
    refused = await client.delete(org, headers={**narrow, "If-Match": "1"})
    assert (refused.status_code, refused.json()["code"]) == (403, "scope.denied")
    assert (await client.delete(org, headers={**full, "If-Match": "1"})).status_code == 204

    url = f"{API}/companies/{company}"
    for r in (
        await client.post(f"{url}/restore", headers=narrow),
        await client.delete(url, headers=narrow),
    ):
        assert (r.status_code, r.json()["code"]) == (403, "scope.denied")
    assert "restore" not in await _actions(admin_engine, company)
    ok = await client.post(f"{url}/restore", headers=full)
    assert ok.status_code == 200, ok.text


async def test_warehouse_restore_follows_the_delete_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    """Gudang terlihat lewat scope gudang, tetapi cabangnya di luar scope → hapus & pulihkan 403."""
    perms = [VIEW, RESTORE, PURGE, "org.warehouse.view", "org.warehouse.delete"]
    narrow = await _hdr(
        app, client, admin_engine, world, perms,
        scopes=[ScopeSpec(company_id=world.company_x, warehouse_id=world.wh_a)],
    )  # fmt: skip
    org = f"/api/v1/org/warehouses/{world.wh_a}"
    refused = await client.delete(org, headers={**narrow, "If-Match": "1"})
    assert (refused.status_code, refused.json()["code"]) == (403, "scope.denied")
    full = await _hdr(app, client, admin_engine, world, perms)
    assert (await client.delete(org, headers={**full, "If-Match": "1"})).status_code == 204
    url = f"{API}/warehouses/{world.wh_a}"
    for r in (
        await client.post(f"{url}/restore", headers=narrow),
        await client.delete(url, headers=narrow),
    ):
        assert (r.status_code, r.json()["code"]) == (403, "scope.denied")
    assert (await client.post(f"{url}/restore", headers=full)).status_code == 200


async def test_purge_removes_row_and_writes_audit(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    target = await _gone(factory, world, "ZD")
    h = await _hdr(app, client, admin_engine, world, [VIEW, PURGE, *ENTITY])
    r = await client.delete(f"{API}/branches/{target}", headers=h)
    assert r.status_code == 204, r.text
    assert "purge" in await _actions(admin_engine, target)
    async with admin_engine.connect() as conn:
        n = await conn.scalar(text("SELECT count(*) FROM branches WHERE id = :i"), {"i": target})
    assert n == 0


async def test_pagination_window_is_capped(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, [VIEW, *ENTITY])
    ok = await client.get(API, params={"page": 25, "page_size": 200}, headers=h)
    assert ok.status_code == 200
    for page, size in ((26, 200), (10_000, 200), (5001, 1)):
        r = await client.get(API, params={"page": page, "page_size": size}, headers=h)
        assert (r.status_code, r.json()["code"]) == (422, "request.invalid")
