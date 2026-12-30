# ruff: noqa: F811
"""API member (#65) pada PostgreSQL nyata dengan RLS aktif: jangkauan baca, ganti role & scope."""

from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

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
from tests.integration.test_iam_role_api import owner  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/iam/members"
VIEW, EDIT = "iam.member.view", "iam.member.edit"
ADMIN = [VIEW, EDIT, "org.company.view"]
Headers = dict[str, str]


async def _actor(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, tenant_id: UUID, **member: Any
) -> tuple[Headers, UUID, UUID]:
    """(headers, user_id, membership_id) admin non-Owner."""
    member.setdefault("permissions", ADMIN)
    if "scopes" not in member:
        member.setdefault("scope_all", True)
    user_id, email, member_id, _ = await add_member(admin, tenant_id, **member)
    return await tenant_headers(app, client, user_id, email, tenant_id), user_id, member_id


@pytest.fixture
async def headers(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> Headers:
    return (await _actor(app, client, admin_engine, world.tenant_id))[0]


async def _put(
    client: httpx.AsyncClient, headers: Headers, member_id: Any, part: str, body: Any
) -> httpx.Response:
    """PUT dengan versi terbaru (dibaca langsung lewat GET bila terlihat)."""
    current = await client.get(f"{API}/{member_id}", headers=headers)
    version = current.headers.get("ETag", '"1"')
    return await client.put(
        f"{API}/{member_id}/{part}", json=body, headers=headers | {"If-Match": version}
    )


async def _owner_member(admin: AsyncEngine, world: World) -> UUID:
    async with admin.connect() as conn:
        sql = text("SELECT id FROM iam_memberships WHERE tenant_id = :t AND user_id = :u")
        row = await conn.execute(sql, {"t": world.tenant_id, "u": world.owner_id})
        return UUID(str(row.scalar_one()))


async def test_list_filter_and_detail(
    client: httpx.AsyncClient, world: World, headers: Headers, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    user_id, email, member_id, role_id = await add_member(
        admin_engine, tid, permissions=["org.company.view"], scopes=[ScopeSpec(world.company_x)]
    )
    _, off_email, off_id, _ = await add_member(admin_engine, tid, status="inactive")
    listed = (await client.get(API, headers=headers)).json()
    by_id = {item["id"]: item for item in listed["items"]}
    assert len(by_id) == 4 and listed["has_more"] is False  # Owner, pemanggil, dan dua di atas
    assert by_id[str(member_id)]["roles"][0]["id"] == str(role_id)
    assert "permissions" not in by_id[str(member_id)]["roles"][0]
    assert by_id[str(await _owner_member(admin_engine, world))]["roles"][0]["grants_all"] is True

    async def ids(**params: Any) -> list[str]:
        page = (await client.get(API, params=params, headers=headers)).json()
        return [item["id"] for item in page["items"]]

    assert await ids(status="inactive") == [str(off_id)]
    assert await ids(q=email.upper()) == [str(member_id)]
    assert await ids(q=off_email, status="active") == []
    assert await ids(q="%") == [] and await ids(q="_") == []  # literal, bukan wildcard
    pages = [await ids(page=n, page_size=1) for n in range(1, 6)]
    assert sorted(i for page in pages for i in page) == sorted(by_id) and pages[4] == []

    detail = await client.get(f"{API}/{member_id}", headers=headers)
    body = detail.json()
    assert detail.headers["ETag"] == f'"{body["version"]}"'
    assert body["user_id"] == str(user_id) and body["email"] == email
    assert body["roles"][0]["permissions"] == ["org.company.view"]
    assert body["scopes"] == [
        {"company_id": str(world.company_x), "branch_id": None, "warehouse_id": None}
    ]


@pytest.mark.parametrize(
    "query", ["page=0", "page_size=201", "status=x", "q=%00", "q=" + "a" * 101]
)
async def test_invalid_list_parameters(
    client: httpx.AsyncClient, headers: Headers, query: str
) -> None:
    assert (await client.get(f"{API}?{query}", headers=headers)).status_code == 422


async def test_replace_roles_and_scopes(
    client: httpx.AsyncClient, world: World, headers: Headers, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    _, _, member_id, old_role = await add_member(admin_engine, tid, permissions=[VIEW])
    *_, new_role = await add_member(admin_engine, tid, permissions=["org.company.view"])
    changed = await _put(client, headers, member_id, "roles", {"role_ids": [str(new_role)] * 2})
    assert changed.status_code == 200, changed.text
    assert [r["id"] for r in changed.json()["roles"]] == [str(new_role)]
    events = await _events(admin_engine, tid, "iam.member.roles_changed")
    mine = [e for e in events if e["membership_id"] == str(member_id)]
    assert mine[-1]["added_role_ids"] == [str(new_role)]
    assert mine[-1]["removed_role_ids"] == [str(old_role)]

    rows = [
        {"company_id": str(world.company_y), "branch_id": None, "warehouse_id": None},
        {"company_id": str(world.company_x), "branch_id": str(world.branch_a)}
        | {"warehouse_id": None},
        {"company_id": str(world.company_x), "branch_id": None} | {"warehouse_id": str(world.wh_x)},
    ]
    scoped = await _put(client, headers, member_id, "scopes", {"scope_all": False, "scopes": rows})
    assert scoped.status_code == 200, scoped.text
    key = str
    assert sorted(scoped.json()["scopes"], key=key) == sorted(rows, key=key)
    every = await _put(client, headers, member_id, "scopes", {"scope_all": True, "scopes": []})
    assert every.json()["scope_all"] is True and every.json()["scopes"] == []


async def test_version_covers_roles_and_scopes(
    client: httpx.AsyncClient, world: World, headers: Headers, admin_engine: AsyncEngine
) -> None:
    """Form lama tidak boleh mengembalikan akses yang baru saja dicabut admin lain."""
    tid = world.tenant_id
    _, _, member_id, role_id = await add_member(
        admin_engine, tid, permissions=[VIEW], scopes=[ScopeSpec(world.company_x)]
    )
    url = f"{API}/{member_id}"
    old = {"If-Match": (await client.get(url, headers=headers)).headers["ETag"]}
    revoked = await client.put(f"{url}/roles", json={"role_ids": []}, headers=headers | old)
    assert revoked.status_code == 200
    stale = await client.put(
        f"{url}/roles", json={"role_ids": [str(role_id)]}, headers=headers | old
    )
    assert stale.status_code == 409 and stale.json()["code"] == "record.version_conflict"
    narrowed = await _put(client, headers, member_id, "scopes", {"scope_all": False, "scopes": []})
    assert narrowed.status_code == 200
    assert narrowed.headers["ETag"] not in (old["If-Match"], revoked.headers["ETag"])
    same = await _put(client, headers, member_id, "scopes", {"scope_all": False, "scopes": []})
    assert same.headers["ETag"] == narrowed.headers["ETag"]  # tanpa perubahan
    missing = await client.put(f"{url}/roles", json={"role_ids": []}, headers=headers)
    assert missing.status_code == 428


async def test_reach_is_the_same_for_list_detail_and_edit(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    """Terlihat di daftar ⇔ detail 200 ⇔ boleh diubah; selain itu 404 (tanpa oracle, #194)."""
    w, tid = world, world.tenant_id
    x, y = w.company_x, w.company_y
    targets = {
        "kosong": [],
        "x": [ScopeSpec(x)],
        "y": [ScopeSpec(y)],
        "xa": [ScopeSpec(x, branch_id=w.branch_a)],
        "xb": [ScopeSpec(x, branch_id=w.branch_b)],
        "x-wh": [ScopeSpec(x, warehouse_id=w.wh_x)],
        "xa+xb": [ScopeSpec(x, branch_id=w.branch_a), ScopeSpec(x, branch_id=w.branch_b)],
        "x+y": [ScopeSpec(x), ScopeSpec(y)],
        "xa+y": [ScopeSpec(x, branch_id=w.branch_a), ScopeSpec(y)],
    }
    members = {
        name: str((await add_member(admin_engine, tid, scopes=rows))[2])
        for name, rows in targets.items()
    }
    members["semua"] = str((await add_member(admin_engine, tid, scope_all=True))[2])
    cases: list[tuple[list[ScopeSpec], set[str]]] = [
        ([ScopeSpec(x)], {"kosong", "x", "xa", "xb", "x-wh", "xa+xb"}),
        ([ScopeSpec(x, branch_id=w.branch_a)], {"kosong", "xa"}),
        ([ScopeSpec(x, warehouse_id=w.wh_x)], {"kosong", "x-wh"}),
        ([ScopeSpec(x, branch_id=w.branch_a), ScopeSpec(y)], {"kosong", "y", "xa", "xa+y"}),
        ([], {"kosong"}),
    ]
    for scopes, expected in cases:
        actor, _, self_id = await _actor(app, client, admin_engine, tid, scopes=scopes)
        page = (await client.get(API, params={"page_size": 200}, headers=actor)).json()
        listed = {item["id"] for item in page["items"]}
        assert str(self_id) in listed  # dirinya sendiri selalu terlihat
        seen = {name for name, member_id in members.items() if member_id in listed}
        assert seen == expected, scopes
        for name, member_id in members.items():
            wanted = 200 if name in expected else 404
            detail = await client.get(f"{API}/{member_id}", headers=actor)
            edit = await _put(client, actor, member_id, "roles", {"role_ids": []})
            assert (detail.status_code, edit.status_code) == (wanted, wanted), (scopes, name)


async def test_non_owner_limits_when_changing_access(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    actor, _, self_id = await _actor(
        app, client, admin_engine, tid, scopes=[ScopeSpec(world.company_x)]
    )
    _, _, target, _ = await add_member(admin_engine, tid, scopes=[ScopeSpec(world.company_x)])
    *_, stronger_role = await add_member(admin_engine, tid, permissions=["org.company.delete"])
    owner_role = await _owner_role_id(admin_engine, tid)
    for role in (stronger_role, owner_role):  # izin yang tidak dipegang aktor
        response = await _put(client, actor, target, "roles", {"role_ids": [str(role)]})
        assert response.status_code == 403
    outside = {"company_id": str(world.company_y)}
    unknown = {"company_id": str(uuid4())}
    for body in (
        {"scope_all": True, "scopes": []},
        {"scope_all": False, "scopes": [outside]},
        {"scope_all": False, "scopes": [unknown]},  # sama dengan di luar scope: tanpa oracle
    ):
        assert (await _put(client, actor, target, "scopes", body)).status_code == 403
    # Diri sendiri: selalu ditolak, juga tanpa perubahan.
    same = {"scope_all": False, "scopes": [{"company_id": str(world.company_x)}]}
    assert (await _put(client, actor, self_id, "scopes", same)).status_code == 403
    assert (await _put(client, actor, self_id, "roles", {"role_ids": []})).status_code == 403
    # Member berizin lebih luas: role-nya pun tidak boleh dilepas.
    _, _, stronger, _ = await add_member(admin_engine, tid, permissions=["org.company.delete"])
    assert (await _put(client, actor, stronger, "roles", {"role_ids": []})).status_code == 403


async def test_retired_codes_do_not_block_an_admin(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    """Role lama bisa menyimpan kode yang sudah dilepas (#377): tidak memberi hak apa pun, jadi admin
    yang tidak memilikinya tetap boleh memberi role itu, mencabutnya, dan menangguhkan pemegangnya.
    """
    tid = world.tenant_id
    actor, *_ = await _actor(
        app, client, admin_engine, tid, scope_all=True, permissions=[*ADMIN, "iam.member.delete"]
    )
    _, _, holder, old_role = await add_member(admin_engine, tid, permissions=["org.company.view"])
    async with admin_engine.begin() as conn:
        sql = "UPDATE iam_roles SET permissions = permissions || :c WHERE id = :i"
        await conn.execute(text(sql), {"c": ["core.notifications.view"], "i": old_role})
    _, _, target, _ = await add_member(admin_engine, tid, permissions=[])
    given = await _put(client, actor, target, "roles", {"role_ids": [str(old_role)]})
    assert given.status_code == 200, given.text
    assert (await _put(client, actor, target, "roles", {"role_ids": []})).status_code == 200
    suspended = await client.post(f"{API}/{holder}/suspend", headers=actor)
    assert suspended.status_code == 200, suspended.text


async def test_only_owner_changes_owner_access(
    app: Any,
    client: httpx.AsyncClient,
    world: World,
    headers: Headers,
    owner: Headers,
    admin_engine: AsyncEngine,
) -> None:
    owner_member = await _owner_member(admin_engine, world)
    for part, body in (
        ("roles", {"role_ids": []}),
        ("scopes", {"scope_all": True, "scopes": []}),
    ):
        assert (await _put(client, headers, owner_member, part, body)).status_code == 403
    _, _, target, _ = await add_member(admin_engine, world.tenant_id)
    owner_role = str(await _owner_role_id(admin_engine, world.tenant_id))
    promoted = await _put(client, owner, target, "roles", {"role_ids": [owner_role]})
    assert promoted.status_code == 200 and promoted.json()["roles"][0]["grants_all"] is True
    assert (await _put(client, owner, target, "roles", {"role_ids": []})).status_code == 200


async def test_references_must_exist_and_match(
    client: httpx.AsyncClient, world: World, headers: Headers, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    other = await build_world(admin_engine)
    *_, foreign_role = await add_member(admin_engine, other.tenant_id, permissions=[VIEW])
    _, _, target, _ = await add_member(admin_engine, tid)
    async with admin_engine.begin() as conn:
        b = {"b": world.branch_b}
        await conn.execute(text("UPDATE warehouses SET deleted_at = now() WHERE branch_id = :b"), b)
        await conn.execute(text("UPDATE branches SET deleted_at = now() WHERE id = :b"), b)
    for role in (uuid4(), foreign_role):
        response = await _put(client, headers, target, "roles", {"role_ids": [str(role)]})
        assert response.status_code == 422
        assert response.json()["code"] == "record.reference_invalid"
    x = str(world.company_x)
    for scope in (
        {"company_id": str(uuid4())},
        {"company_id": str(other.company_x)},
        {"company_id": x, "branch_id": str(uuid4())},
        {"company_id": x, "branch_id": str(world.branch_b)},  # di Recycle Bin
        {"company_id": str(world.company_y), "branch_id": str(world.branch_a)},  # beda company
        {"company_id": str(world.company_y), "warehouse_id": str(world.wh_a)},
    ):
        body = {"scope_all": False, "scopes": [scope]}
        response = await _put(client, headers, target, "scopes", body)
        assert response.status_code == 422, scope
        assert response.json()["code"] == "record.reference_invalid"


async def test_scope_of_a_deleted_unit_can_be_kept_or_removed(
    client: httpx.AsyncClient, world: World, headers: Headers, admin_engine: AsyncEngine
) -> None:
    """Baris lama yang unitnya sudah dihapus tidak menghalangi perubahan lain."""
    old = ScopeSpec(world.company_x, branch_id=world.branch_a)
    _, _, target, _ = await add_member(admin_engine, world.tenant_id, scopes=[old])
    async with admin_engine.begin() as conn:
        sql = text("UPDATE branches SET deleted_at = now() WHERE id = :b")
        await conn.execute(sql, {"b": world.branch_a})
    kept = {"company_id": str(world.company_x), "branch_id": str(world.branch_a)}
    added = {"company_id": str(world.company_y)}
    for scopes in ([kept, added], [added]):
        response = await _put(
            client, headers, target, "scopes", {"scope_all": False, "scopes": scopes}
        )
        assert response.status_code == 200 and len(response.json()["scopes"]) == len(scopes)


@pytest.mark.parametrize(
    ("part", "body"),
    [
        ("roles", {}),
        ("roles", {"role_ids": None}),
        ("roles", {"role_ids": ["x"]}),
        ("roles", {"role_ids": [], "status": "inactive"}),
        ("roles", {"role_ids": [str(UUID(int=n)) for n in range(51)]}),
        ("scopes", {"scopes": []}),
        ("scopes", {"scope_all": True, "scopes": [{"company_id": str(UUID(int=1))}]}),
        (
            "scopes",
            {
                "scope_all": False,
                "scopes": [
                    {
                        "company_id": str(UUID(int=1)),
                        "branch_id": str(UUID(int=2)),
                        "warehouse_id": str(UUID(int=3)),
                    }
                ],
            },
        ),
        ("scopes", {"scope_all": False, "scopes": [{"company_id": str(UUID(int=1))}] * 101}),
    ],
)
async def test_invalid_bodies(
    client: httpx.AsyncClient,
    world: World,
    headers: Headers,
    admin_engine: AsyncEngine,
    part: str,
    body: dict[str, Any],
) -> None:
    _, _, target, _ = await add_member(admin_engine, world.tenant_id)
    assert (await _put(client, headers, target, part, body)).status_code == 422


async def test_permission_per_endpoint(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    viewer, *_ = await _actor(app, client, admin_engine, tid, permissions=[VIEW])
    editor, *_ = await _actor(app, client, admin_engine, tid, permissions=[EDIT])
    nobody, *_ = await _actor(app, client, admin_engine, tid, permissions=["iam.role.view"])
    _, _, target, _ = await add_member(admin_engine, tid)
    assert (await client.get(API, headers=viewer)).status_code == 200
    # Tanpa izin lihat, `PUT` tanpa perubahan pun tidak boleh mengembalikan detail member.
    for actor in (viewer, editor):
        assert (await _put(client, actor, target, "roles", {"role_ids": []})).status_code == 403
    for url in (API, f"{API}/{target}"):
        assert (await client.get(url, headers=nobody)).status_code == 403


async def test_edit_permission_is_checked_again_under_the_lock(
    world: World, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    user_id, *_ = await add_member(admin_engine, tid, permissions=[VIEW], scope_all=True)
    _, _, target, _ = await add_member(admin_engine, tid)
    async with tenant_session(admin_engine, tid) as session:
        with pytest.raises(PermissionDenied):
            await services.replace_member_roles(
                session, actor_id=user_id, membership_id=target, role_ids=[], expected_version=1
            )
        with pytest.raises(PermissionDenied):
            await services.replace_member_scopes(
                session,
                actor_id=user_id,
                membership_id=target,
                scope_all=False,
                scopes=[],
                expected_version=1,
            )
        for status in ("inactive", "active"):
            with pytest.raises(PermissionDenied):
                await services.set_member_status(
                    session, actor_id=user_id, membership_id=target, status=status
                )


async def test_user_deactivated_while_waiting_holds_no_permission(
    world: World, admin_engine: AsyncEngine
) -> None:
    """`users.is_active` dimatikan saat request menunggu kunci tenant (#260): juga Owner."""
    tid = world.tenant_id
    admin, *_ = await add_member(admin_engine, tid, permissions=ADMIN, scope_all=True)
    _, _, target, _ = await add_member(admin_engine, tid)
    for actor in (admin, world.owner_id):
        async with tenant_session(admin_engine, tid) as session:
            sql = text("UPDATE users SET is_active = false WHERE id = :u")
            await session.execute(sql, {"u": actor})
            with pytest.raises(PermissionDenied):
                await services.set_member_status(
                    session, actor_id=actor, membership_id=target, status="inactive"
                )
            with pytest.raises(PermissionDenied):
                await services.replace_member_scopes(
                    session,
                    actor_id=actor,
                    membership_id=target,
                    scope_all=False,
                    scopes=[],
                    expected_version=1,
                )
            with pytest.raises(PermissionDenied):
                await services.add_role(session, actor_id=actor, name="Baru")
            with pytest.raises(PermissionDenied):  # tanpa kode izin: hanya guard scope yang menahan
                await services.set_scopes(
                    session, actor_id=actor, membership_id=target, scopes=[], scope_all=True
                )
