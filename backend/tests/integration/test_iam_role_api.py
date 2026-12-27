# ruff: noqa: F811
"""API role (#65) pada PostgreSQL nyata dengan RLS aktif: isolasi tenant, permission, guard §9."""

from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.iam.registry import registry
from app.framework.errors import PermissionDenied
from app.modules.iam import services
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import (
    World,
    add_member,
    build_world,
    tenant_headers,
    tenant_session,
)
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import (  # noqa: F401
    _events,
    _owner_role_id,
    app,
    client,
    factory,
    iam_tables,
    world,
)
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/iam/roles"
VIEW, CREATE, EDIT = "iam.role.view", "iam.role.create", "iam.role.edit"
ADMIN = [VIEW, CREATE, EDIT, "org.company.view"]
Headers = dict[str, str]


async def _headers(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, tenant_id: UUID, **member: Any
) -> Headers:
    member.setdefault("permissions", ADMIN)
    if "scopes" not in member:
        member.setdefault("scope_all", True)
    user_id, email, *_ = await add_member(admin, tenant_id, **member)
    return await tenant_headers(app, client, user_id, email, tenant_id)


@pytest.fixture
async def headers(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> Headers:
    return await _headers(app, client, admin_engine, world.tenant_id)


@pytest.fixture
async def owner(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> Headers:
    async with admin_engine.connect() as conn:
        sql = text("SELECT email FROM users WHERE id = :u")
        email = (await conn.execute(sql, {"u": world.owner_id})).scalar_one()
    return await tenant_headers(app, client, world.owner_id, email, world.tenant_id)


async def _create(client: httpx.AsyncClient, headers: Headers, **body: Any) -> dict[str, Any]:
    response = await client.post(API, json={"name": "Operator", **body}, headers=headers)
    assert response.status_code == 201, response.text
    assert response.headers["ETag"] == '"1"'
    return dict(response.json())


async def test_create_read_list_and_patch_role(
    client: httpx.AsyncClient, world: World, headers: Headers, admin_engine: AsyncEngine
) -> None:
    role = await _create(
        client, headers, name="  Operator  ", permissions=[VIEW, "org.company.view"]
    )
    assert role["name"] == "Operator" and role["permissions"] == [VIEW, "org.company.view"]
    assert role["template_key"] is None and role["grants_all"] is False

    listed = (await client.get(API, headers=headers)).json()
    names = [r["name"] for r in listed["items"]]
    assert "Operator" in names and "Owner" in names and names == sorted(names, key=str.lower)
    first = (await client.get(f"{API}?page_size=1", headers=headers)).json()
    assert len(first["items"]) == 1 and first["has_more"] is True

    url = f"{API}/{role['id']}"
    body = {"name": "Operator Toko", "description": "Shift pagi", "permissions": [VIEW]}
    changed = await client.patch(url, json=body, headers=headers | {"If-Match": '"1"'})
    assert changed.status_code == 200, changed.text
    assert {k: changed.json()[k] for k in body} == body
    current = await client.get(url, headers=headers)
    assert current.json() == changed.json()
    assert current.headers["ETag"] == changed.headers["ETag"]

    stale = await client.patch(url, json={"name": "X"}, headers=headers | {"If-Match": '"1"'})
    assert stale.status_code == 409 and stale.json()["code"] == "record.version_conflict"
    missing = await client.patch(url, json={"name": "X"}, headers=headers)
    assert missing.status_code == 428
    events = await _events(admin_engine, world.tenant_id, "iam.role.permissions_changed")
    assert [e["removed"] for e in events if e["role_id"] == role["id"]] == [["org.company.view"]]


async def test_patch_without_a_change_keeps_the_version(
    client: httpx.AsyncClient, headers: Headers
) -> None:
    role = await _create(client, headers, permissions=[VIEW])
    same = {"name": "Operator", "description": "", "permissions": [VIEW]}
    response = await client.patch(
        f"{API}/{role['id']}", json=same, headers=headers | {"If-Match": '"1"'}
    )
    assert response.status_code == 200 and response.json()["version"] == 1


@pytest.mark.parametrize(
    "body",
    [
        {"name": " "},
        {"name": "x" * 101},
        {"name": "a\x00b"},
        {"name": "a\u202eb"},
        {"name": "Owner\ufe0f"},
        {"name": "\u3164"},
        {"name": "Owner\u180b"},
        {"name": "A", "permissions": ["org.company.fly"]},
        {"name": "A", "description": "a\x00"},
        {"name": "A", "description": "a\u202eb"},
        {"name": "A", "grants_all": True},
        {"name": "A", "template_key": "owner"},
    ],
)
async def test_invalid_role_input_is_rejected(
    client: httpx.AsyncClient, headers: Headers, body: dict[str, Any]
) -> None:
    assert (await client.post(API, json=body, headers=headers)).status_code == 422


async def test_patch_rejects_null_and_unknown_fields(
    client: httpx.AsyncClient, headers: Headers
) -> None:
    role = await _create(client, headers)
    for body in ({"name": None}, {"permissions": None}, {"grants_all": True}):
        response = await client.patch(
            f"{API}/{role['id']}", json=body, headers=headers | {"If-Match": '"1"'}
        )
        assert response.status_code == 422, body


async def test_duplicate_name_is_a_conflict_on_create_and_rename(
    client: httpx.AsyncClient, headers: Headers
) -> None:
    await _create(client, headers)
    other = await _create(client, headers, name="Loket")
    again = await client.post(API, json={"name": "OPERATOR"}, headers=headers)
    rename = await client.patch(
        f"{API}/{other['id']}", json={"name": "operator"}, headers=headers | {"If-Match": '"1"'}
    )
    for response in (again, rename):
        assert response.status_code == 409
        assert response.json()["code"] == "iam.role_name_conflict"
    assert (await client.get(f"{API}/{other['id']}", headers=headers)).json()["name"] == "Loket"


async def test_roles_are_isolated_between_tenants(
    app: Any,
    client: httpx.AsyncClient,
    world: World,
    headers: Headers,
    admin_engine: AsyncEngine,
) -> None:
    role = await _create(client, headers)
    other = await build_world(admin_engine)
    outsider = await _headers(app, client, admin_engine, other.tenant_id)
    url = f"{API}/{role['id']}"
    assert (await client.get(url, headers=outsider)).status_code == 404
    patched = await client.patch(url, json={"name": "X"}, headers=outsider | {"If-Match": '"1"'})
    assert patched.status_code == 404
    listed = (await client.get(f"{API}?page_size=200", headers=outsider)).json()["items"]
    assert role["id"] not in {r["id"] for r in listed}
    await _create(client, outsider)  # nama sama di tenant lain boleh


@pytest.mark.parametrize("held", [[], [VIEW], [VIEW, CREATE]])
async def test_each_endpoint_needs_its_own_permission(
    app: Any,
    client: httpx.AsyncClient,
    world: World,
    headers: Headers,
    admin_engine: AsyncEngine,
    held: list[str],
) -> None:
    role = await _create(client, headers, permissions=[VIEW] if held else [])
    mine = await _headers(app, client, admin_engine, world.tenant_id, permissions=held)
    view = 200 if VIEW in held else 403
    for path in (API, f"{API}/{role['id']}", "/api/v1/iam/permissions"):
        assert (await client.get(path, headers=mine)).status_code == view
    created = await client.post(API, json={"name": "Baru"}, headers=mine)
    assert created.status_code == (201 if CREATE in held else 403)
    patched = await client.patch(
        f"{API}/{role['id']}", json={"name": "X"}, headers=mine | {"If-Match": '"1"'}
    )
    assert patched.status_code == 403


async def test_non_owner_cannot_grant_or_touch_permissions_they_do_not_hold(
    client: httpx.AsyncClient, world: World, headers: Headers, owner: Headers
) -> None:
    powerful = ["org.company.delete"]
    denied = await client.post(API, json={"name": "A", "permissions": powerful}, headers=headers)
    assert denied.status_code == 403 and denied.json()["code"] == "permission.denied"
    mine = await _create(client, headers, permissions=[VIEW])
    theirs = await _create(client, owner, name="Kuat", permissions=powerful)
    attempts: list[tuple[str, dict[str, Any]]] = [
        (mine["id"], {"permissions": powerful}),
        (theirs["id"], {"permissions": []}),  # melemahkan
        (theirs["id"], {"name": "Operator biasa"}),  # menyamarkan
        (theirs["id"], {}),
    ]
    for role_id, body in attempts:
        # Versi usang pun 403, bukan 409: respons tidak mengungkap isi role di luar jangkauan.
        for version in ('"1"', '"9"') if role_id == theirs["id"] else ('"1"',):
            response = await client.patch(
                f"{API}/{role_id}", json=body, headers=headers | {"If-Match": version}
            )
            assert response.status_code == 403, (role_id, body)


async def test_role_held_outside_the_actor_scope_cannot_be_changed(
    app: Any, client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    limited = await _headers(
        app, client, admin_engine, world.tenant_id, scopes=[ScopeSpec(world.company_x)]
    )
    ids = {}
    for company in (world.company_x, world.company_y):
        *_, role_id = await add_member(
            admin_engine, world.tenant_id, permissions=[VIEW], scopes=[ScopeSpec(company)]
        )
        ids[company] = role_id
    cases = [
        (world.company_x, {"permissions": []}, 200),
        (world.company_y, {"permissions": []}, 403),
        (world.company_y, {"name": "Lain"}, 403),
    ]
    for company, body, expected in cases:
        url = f"{API}/{ids[company]}"
        version = (await client.get(url, headers=owner)).headers["ETag"]
        response = await client.patch(url, json=body, headers=limited | {"If-Match": version})
        assert response.status_code == expected, response.text


async def test_owner_role_label_only_by_owner_and_permissions_never(
    client: httpx.AsyncClient,
    world: World,
    headers: Headers,
    owner: Headers,
    admin_engine: AsyncEngine,
) -> None:
    url = f"{API}/{await _owner_role_id(admin_engine, world.tenant_id)}"
    version = {"If-Match": (await client.get(url, headers=owner)).headers["ETag"]}
    label = {"name": "Pemilik"}
    assert (await client.patch(url, json=label, headers=headers | version)).status_code == 403
    denied = await client.patch(url, json={"permissions": [VIEW]}, headers=owner | version)
    assert denied.status_code == 403
    renamed = await client.patch(url, json=label, headers=owner | version)
    assert renamed.status_code == 200 and renamed.json()["grants_all"] is True


async def test_permission_catalogue_lists_every_registered_code(
    client: httpx.AsyncClient, headers: Headers
) -> None:
    menus = (await client.get("/api/v1/iam/permissions", headers=headers)).json()
    codes = {f"{m['module']}.{m['menu']}.{action}" for m in menus for action in m["actions"]}
    assert codes == registry.codes()
    role = next(m for m in menus if (m["module"], m["menu"]) == ("iam", "role"))
    assert role["label_key"] == "iam.role" and role["actions"][:3] == ["view", "create", "edit"]


async def test_lookalike_name_conflicts_with_the_original(
    client: httpx.AsyncClient, headers: Headers
) -> None:
    fullwidth = await client.post(API, json={"name": "\uff21dmin"}, headers=headers)
    assert fullwidth.status_code == 409
    await _create(client, headers, name="Caf\u00e9")
    await _create(client, headers, name="Super Kasir")
    for name in ("Cafe\u0301", "Super  Kasir", "Super\u1680Kasir"):
        lookalike = await client.post(API, json={"name": name}, headers=headers)
        assert lookalike.status_code == 409, ascii(name)


async def test_non_owner_cannot_change_permissions_of_a_role_they_hold(
    app: Any, client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    """Izin sementara (role kedua) tidak boleh disalin ke role sendiri lalu bertahan selamanya."""
    tid = world.tenant_id
    user_id, email, member_id, role_id = await add_member(
        admin_engine, tid, permissions=[VIEW, EDIT], scope_all=True
    )
    assert role_id is not None
    temporary = await _create(client, owner, name="Sementara", permissions=["org.company.delete"])
    async with tenant_session(admin_engine, tid) as session:
        await services.assign_roles(
            session,
            actor_id=None,
            membership_id=member_id,
            role_ids=[role_id, UUID(temporary["id"])],
        )
        await session.commit()
    mine = await tenant_headers(app, client, user_id, email, tid)
    url = f"{API}/{role_id}"
    version = {"If-Match": '"1"'}
    for permissions in ([VIEW, EDIT, "org.company.delete"], [VIEW]):
        response = await client.patch(
            url, json={"permissions": permissions}, headers=mine | version
        )
        assert response.status_code == 403
    unchanged = {"permissions": [VIEW, EDIT], "description": "Penyunting role"}
    assert (await client.patch(url, json=unchanged, headers=mine | version)).status_code == 200


async def test_role_shared_with_a_stronger_member_is_protected(
    app: Any,
    client: httpx.AsyncClient,
    world: World,
    headers: Headers,
    owner: Headers,
    admin_engine: AsyncEngine,
) -> None:
    """Izin member yang lebih luas tidak boleh diubah lewat role kecil miliknya (#258)."""
    tid = world.tenant_id
    strong = await _create(client, owner, name="Kuat", permissions=["org.company.delete"])
    shared = await _create(client, headers, name="Dasar", permissions=[VIEW])
    _, _, member_id, _ = await add_member(admin_engine, tid, status="inactive")

    async def assign(*role_ids: str) -> None:
        async with tenant_session(admin_engine, tid) as session:
            await services.assign_roles(
                session,
                actor_id=None,
                membership_id=member_id,
                role_ids=[UUID(role_id) for role_id in role_ids],
            )
            await session.commit()

    async def patch(actor: Headers, **body: Any) -> int:
        url = f"{API}/{shared['id']}"
        version = {"If-Match": (await client.get(url, headers=actor)).headers["ETag"]}
        return (await client.patch(url, json=body, headers=actor | version)).status_code

    more, less = [VIEW, "org.company.view"], list[str]()
    for other in (strong["id"], str(await _owner_role_id(admin_engine, tid))):
        await assign(shared["id"], other)
        assert await patch(headers, permissions=more) == 403
        assert await patch(headers, permissions=less) == 403
        assert await patch(headers, name="Tidak jadi", permissions=more) == 403
        assert await patch(headers, permissions=[VIEW], description="Tetap boleh") == 200
    assert (await client.get(f"{API}/{shared['id']}", headers=headers)).json()["name"] == "Dasar"
    # Owner selalu boleh; admin yang izinnya setara dengan pemegang juga.
    assert await patch(owner, permissions=more) == 200
    await assign(shared["id"], strong["id"])
    equal = await _headers(
        app, client, admin_engine, tid, permissions=[*ADMIN, "org.company.delete"]
    )
    assert await patch(equal, permissions=[VIEW]) == 200
    # Tanpa pemegang yang lebih kuat, admin biasa kembali boleh.
    await assign(shared["id"])
    assert await patch(headers, permissions=more) == 200


async def test_limited_scope_actor_cannot_edit_tenant_wide_templates(
    app: Any, client: httpx.AsyncClient, world: World, headers: Headers, admin_engine: AsyncEngine
) -> None:
    template = (await _create(client, headers, permissions=[VIEW]))["id"]
    async with admin_engine.begin() as conn:
        sql = text("UPDATE iam_roles SET template_key = 'uji' WHERE id = :i")
        await conn.execute(sql, {"i": UUID(template)})
    limited = await _headers(
        app, client, admin_engine, world.tenant_id, scopes=[ScopeSpec(world.company_x)]
    )
    url, body = f"{API}/{template}", {"permissions": ["org.company.view"]}
    version = {"If-Match": (await client.get(url, headers=headers)).headers["ETag"]}
    assert (await client.patch(url, json=body, headers=limited | version)).status_code == 403
    assert (await client.patch(url, json=body, headers=headers | version)).status_code == 200


async def test_permission_revoked_while_waiting_is_noticed(
    world: World, admin_engine: AsyncEngine
) -> None:
    """Service mengecek ulang `iam.role.*` setelah kunci tenant didapat."""
    tid = world.tenant_id
    user_id, *_ = await add_member(admin_engine, tid, permissions=[VIEW], scope_all=True)
    *_, empty = await add_member(admin_engine, tid, permissions=[], scope_all=True)
    assert empty is not None
    async with tenant_session(admin_engine, tid) as session:
        with pytest.raises(PermissionDenied):
            await services.add_role(session, actor_id=user_id, name="Kosong")
        with pytest.raises(PermissionDenied):
            await services.edit_role(
                session,
                actor_id=user_id,
                role_id=empty,
                values={"name": "Lain"},
                expected_version=1,
            )


async def test_stale_permission_codes_do_not_block_editing_and_are_removed(
    client: httpx.AsyncClient, headers: Headers, admin_engine: AsyncEngine
) -> None:
    role = await _create(client, headers, permissions=[VIEW])
    async with admin_engine.begin() as conn:
        sql = text("UPDATE iam_roles SET permissions = permissions || :c WHERE id = :i")
        await conn.execute(sql, {"c": ["old.module.view"], "i": UUID(role["id"])})
    url = f"{API}/{role['id']}"
    current = await client.get(url, headers=headers)
    assert current.json()["permissions"] == [VIEW]
    for body in ({"name": "Baru"}, {"permissions": [VIEW]}):
        version = {"If-Match": (await client.get(url, headers=headers)).headers["ETag"]}
        assert (await client.patch(url, json=body, headers=headers | version)).status_code == 200
        async with admin_engine.connect() as conn:
            sql = text("SELECT permissions FROM iam_roles WHERE id = :i")
            stored = (await conn.execute(sql, {"i": UUID(role["id"])})).scalar_one()
        assert ("old.module.view" in stored) is ("permissions" not in body)
