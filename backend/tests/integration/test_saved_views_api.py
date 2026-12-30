# ruff: noqa: F811
"""API `/api/v1/views` pada PostgreSQL+RLS (#367, CORE-UX-01).

Isolasi per rute juga dijalankan harness (`tests/isolation/specs.py`).
"""

import asyncio
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.ids import uuid7
from app.modules.enablement.controllers import get_module_registry
from tests.integration.iam_helpers import World, add_member, build_world, tenant_headers
from tests.integration.test_auth import _client, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import client, iam_tables, world  # noqa: F401
from tests.integration.test_meta_api import (  # noqa: F401
    FakeCustomFields,
    _registry,
    app,
    factory,
    fake,
)
from tests.integration.test_module_enablement import mod_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

URL = "/api/v1/views"
MODEL = "org.company"
VIEW = "org.company.view"

Headers = dict[str, str]


async def _member(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, tenant: UUID, perms: list[str]
) -> Headers:
    user_id, email, *_ = await add_member(admin, tenant, permissions=perms, scope_all=True)
    return await tenant_headers(app, client, user_id, email, tenant)


@pytest.fixture
async def me(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> Headers:
    return await _member(app, client, admin_engine, world.tenant_id, [VIEW])


def _body(name: str = "Aktif", **extra: Any) -> dict[str, Any]:
    definition = {
        "search": "pt",
        "filters": {"code": "X"},
        "sort": {"key": "code", "dir": "desc"},
        "columns": ["code", "legal_name"],
        "groupBy": None,
    }
    return {"model": MODEL, "name": name, "definition": definition, **extra}


async def _create(client: httpx.AsyncClient, hdr: Headers, name: str, **extra: Any) -> Any:
    response = await client.post(URL, json=_body(name, **extra), headers=hdr)
    assert response.status_code == 201, response.text
    return response.json()


async def _list(client: httpx.AsyncClient, hdr: Headers) -> list[dict[str, Any]]:
    response = await client.get(URL, params={"model": MODEL}, headers=hdr)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


async def test_crud_and_hard_delete(
    client: httpx.AsyncClient, me: Headers, admin_engine: AsyncEngine
) -> None:
    view = await _create(client, me, "  Aktif  ")
    assert view["name"] == "Aktif" and view["model"] == MODEL and view["version"] == 1
    assert view["definition"] == _body()["definition"] and view["is_default"] is False
    assert await _list(client, me) == [view]

    url = f"{URL}/{view['id']}"
    assert (await client.put(url, json={"name": "B"}, headers=me)).status_code == 428
    match = {**me, "If-Match": "1"}
    renamed = await client.put(url, json={"name": "aktif"}, headers=match)  # ganti huruf saja
    assert renamed.status_code == 200 and renamed.json()["version"] == 2
    assert renamed.headers["ETag"] == '"2"'
    stale = await client.put(url, json={"name": "C"}, headers=match)
    assert stale.status_code == 409 and stale.json()["code"] == "record.version_conflict"
    changed = await client.put(url, json={"definition": {}}, headers={**me, "If-Match": "2"})
    assert changed.json()["name"] == "aktif"
    assert changed.json()["definition"] == {
        "search": "",
        "filters": {},
        "sort": None,
        "columns": [],
        "groupBy": None,
    }

    assert (await client.delete(url, headers=me)).status_code == 204
    assert (await client.delete(url, headers=me)).status_code == 404
    async with admin_engine.connect() as conn:
        rows = await conn.scalar(
            text("SELECT count(*) FROM saved_views WHERE id = :i"), {"i": UUID(view["id"])}
        )
    assert rows == 0


async def test_definition_and_name_never_reach_audit_log(
    client: httpx.AsyncClient, me: Headers, admin_engine: AsyncEngine, world: World
) -> None:
    view = await _create(client, me, "rahasia-nama", is_default=True)
    url = f"{URL}/{view['id']}"
    await client.put(url, json={"name": "lain"}, headers={**me, "If-Match": "1"})
    await client.delete(url, headers=me)
    async with admin_engine.connect() as conn:
        rows = await conn.scalar(
            text(
                "SELECT count(*) FROM audit_log WHERE tenant_id = :t "
                "AND (entity_type = 'saved_views' OR entity_id = :i)"
            ),
            {"t": world.tenant_id, "i": UUID(view["id"])},
        )
    assert rows == 0


async def test_single_default_and_unset(client: httpx.AsyncClient, me: Headers) -> None:
    first = await _create(client, me, "a", is_default=True)
    second = await _create(client, me, "b", is_default=True)

    async def defaults() -> list[str]:
        return [v["id"] for v in await _list(client, me) if v["is_default"]]

    assert await defaults() == [second["id"]]
    response = await client.put(f"{URL}/{first['id']}/default", headers=me)
    assert response.status_code == 200 and response.json()["is_default"] is True
    assert await defaults() == [first["id"]]
    again = await client.put(f"{URL}/{first['id']}/default", headers=me)
    assert again.json()["version"] == response.json()["version"]  # tanpa perubahan
    off = await client.delete(f"{URL}/{first['id']}/default", headers=me)
    assert off.status_code == 200 and off.json()["is_default"] is False
    assert await defaults() == []


async def test_duplicate_name_ignores_case(client: httpx.AsyncClient, me: Headers) -> None:
    await _create(client, me, "Laporan")
    other = await _create(client, me, "lain")
    duplicate = await client.post(URL, json=_body(" LAPORAN "), headers=me)
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "view.name_conflict"
    renamed = await client.put(
        f"{URL}/{other['id']}", json={"name": "laporan"}, headers={**me, "If-Match": "1"}
    )
    assert renamed.status_code == 409 and renamed.json()["code"] == "view.name_conflict"


async def test_limit_holds_under_concurrency(client: httpx.AsyncClient, me: Headers) -> None:
    for number in range(49):
        await _create(client, me, f"v{number}")
    responses = await asyncio.gather(
        *(client.post(URL, json=_body(f"race{n}"), headers=me) for n in range(4))
    )
    assert sorted(r.status_code for r in responses) == [201, 409, 409, 409]
    assert {r.json()["code"] for r in responses if r.status_code == 409} == {"view.limit_reached"}
    assert len(await _list(client, me)) == 50


async def test_views_are_private_per_user_and_tenant(
    app: Any, client: httpx.AsyncClient, me: Headers, admin_engine: AsyncEngine, world: World
) -> None:
    view = await _create(client, me, "punyaku", is_default=True)
    other_world = await build_world(admin_engine)
    colleague = await _member(app, client, admin_engine, world.tenant_id, [VIEW])
    outsider = await _member(app, client, admin_engine, other_world.tenant_id, [VIEW])
    url = f"{URL}/{view['id']}"
    for hdr in (colleague, outsider):
        assert await _list(client, hdr) == []
        match = {**hdr, "If-Match": "1"}
        for response in (
            await client.put(url, json={"name": "x"}, headers=match),
            await client.delete(url, headers=hdr),
            await client.put(f"{url}/default", headers=hdr),
            await client.delete(f"{url}/default", headers=hdr),
        ):
            assert response.status_code == 404 and response.json()["code"] == "record.not_found"
        await _create(client, hdr, "punyaku", is_default=True)  # nama & default per pengguna
    assert await _list(client, me) == [view]


async def test_requires_view_permission_and_known_model(
    app: Any, client: httpx.AsyncClient, me: Headers, admin_engine: AsyncEngine, world: World
) -> None:
    nobody = await _member(app, client, admin_engine, world.tenant_id, [])
    assert (await client.get(URL, params={"model": MODEL})).status_code == 401
    for hdr, model in ((nobody, MODEL), (me, "org.unknown")):
        for response in (
            await client.get(URL, params={"model": model}, headers=hdr),
            await client.post(URL, json={**_body(), "model": model}, headers=hdr),
        ):
            assert response.status_code == 404
            assert response.json()["code"] == "meta.model_unknown"


async def test_permission_revoked_hides_existing_view(
    app: Any, client: httpx.AsyncClient, me: Headers, admin_engine: AsyncEngine, world: World
) -> None:
    view = await _create(client, me, "a")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE iam_roles SET permissions = '{}' WHERE tenant_id = :t"),
            {"t": world.tenant_id},
        )
    assert (await client.delete(f"{URL}/{view['id']}", headers=me)).status_code == 404


async def test_disabled_module_is_unknown(app: Any, client: httpx.AsyncClient, me: Headers) -> None:
    app.dependency_overrides[get_module_registry] = lambda: _registry(core=False)
    response = await client.get(URL, params={"model": MODEL}, headers=me)
    assert response.status_code == 404 and response.json()["code"] == "meta.model_unknown"


@pytest.mark.parametrize(
    "definition",
    [
        {"extra": 1},
        {"search": "x" * 201},
        {"search": "a\x00b"},
        {"filters": {f"f{n}": "1" for n in range(51)}},
        {"filters": {"a": 1}},
        {"filters": {"a": "x" * 2001}},
        {"filters": {f"f{n}": "x" * 2000 for n in range(10)}},  # > 16 KB
        {"sort": {"key": "code", "dir": "up"}},
        {"sort": {"key": "code"}},
        {"columns": [f"c{n}" for n in range(101)]},
        {"columns": [1]},
        {"groupBy": 3},
    ],
)
async def test_invalid_definition_is_422(
    client: httpx.AsyncClient, me: Headers, definition: dict[str, Any]
) -> None:
    body = {"model": MODEL, "name": "x", "definition": definition}
    response = await client.post(URL, json=body, headers=me)
    assert response.status_code == 422 and response.json()["code"] == "request.invalid"


@pytest.mark.parametrize("name", ["", "   ", "x" * 61])
async def test_invalid_name_is_422(client: httpx.AsyncClient, me: Headers, name: str) -> None:
    assert (await client.post(URL, json=_body(name), headers=me)).status_code == 422
    assert (await client.post(URL, json=_body("x" * 60), headers=me)).status_code in (201, 409)


async def test_empty_or_null_update_is_422(client: httpx.AsyncClient, me: Headers) -> None:
    url = f"{URL}/{uuid7()}"
    for body in ({}, {"name": None}, {"definition": None}, {"is_default": True}):
        response = await client.put(url, json=body, headers={**me, "If-Match": "1"})
        assert response.status_code == 422
