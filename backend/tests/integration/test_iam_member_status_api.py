# ruff: noqa: F811
"""API aktif/nonaktif member (#65) + guard Owner pada PostgreSQL nyata dengan RLS aktif."""

from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.framework.errors import LastOwnerRequired, PermissionDenied
from app.modules.iam import services
from tests.integration.iam_helpers import (
    World,
    add_member,
    build_world,
    tenant_headers,
    tenant_session,
)
from tests.integration.test_auth import Factory, _login, auth_tables  # noqa: F401
from tests.integration.test_iam import (  # noqa: F401
    EXPORT,
    _events,
    _owner_role_id,
    app,
    client,
    factory,
    iam_tables,
    world,
)
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/iam/members"
EDIT = "iam.member.edit"


async def _owner(admin: AsyncEngine, tenant_id: UUID) -> tuple[UUID, str, UUID]:
    """Owner tambahan (user, email, membership)."""
    user_id, email, member_id, _ = await add_member(admin, tenant_id, permissions=[])
    owner_role = await _owner_role_id(admin, tenant_id)
    async with tenant_session(admin, tenant_id) as session:
        await services.assign_roles(
            session, actor_id=None, membership_id=member_id, role_ids=[owner_role]
        )
        await session.commit()
    return user_id, email, member_id


async def _status(admin: AsyncEngine, member_id: UUID) -> str:
    async with admin.connect() as conn:
        row = await conn.execute(
            text("SELECT status FROM iam_memberships WHERE id = :i"), {"i": member_id}
        )
        return str(row.scalar_one())


async def _owner_member_of_world(admin: AsyncEngine, world: World) -> UUID:
    async with admin.connect() as conn:
        row = await conn.execute(
            text("SELECT id FROM iam_memberships WHERE user_id = :u AND tenant_id = :t"),
            {"u": world.owner_id, "t": world.tenant_id},
        )
        return row.scalar_one()  # type: ignore[no-any-return]


async def test_suspend_and_reactivate_member_with_events_and_audit(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    admin_user, admin_email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[EDIT, EXPORT]
    )
    _, _, target, _ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    headers = await tenant_headers(app, client, admin_user, admin_email, world.tenant_id)

    off = await client.post(f"{API}/{target}/suspend", headers=headers)
    assert off.status_code == 200, off.text
    assert off.json()["status"] == "inactive" and await _status(admin_engine, target) == "inactive"
    again = await client.post(f"{API}/{target}/suspend", headers=headers)  # idempoten
    assert again.status_code == 200
    on = await client.post(f"{API}/{target}/reactivate", headers=headers)
    assert on.status_code == 200 and on.json()["status"] == "active"

    events = [
        (e["from"], e["to"], e["user_id"])
        for e in await _events(admin_engine, world.tenant_id, "iam.member.status_changed")
        if e["membership_id"] == str(target)
    ]
    assert events == [("active", "inactive", admin_user), ("inactive", "active", admin_user)]
    async with admin_engine.connect() as conn:
        count = await conn.execute(
            text(
                "SELECT action, changes FROM audit_log WHERE tenant_id = :t AND entity_id = :i "
                "AND actor_user_id = :a ORDER BY occurred_at, id"
            ),
            {"t": world.tenant_id, "i": target, "a": admin_user},
        )
        rows = count.all()
        assert len(rows) >= 2


async def test_suspended_member_loses_tenant_access(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    admin_user, admin_email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[EDIT, EXPORT]
    )
    _, email, target, _ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    headers = await tenant_headers(app, client, admin_user, admin_email, world.tenant_id)
    login = await _login(client, email, tenant_id=str(world.tenant_id), client="mobile")
    assert login.status_code == 200, login.text
    token = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert (await client.get("/_t/export", headers=token)).status_code == 200

    assert (await client.post(f"{API}/{target}/suspend", headers=headers)).status_code == 200
    # Token yang sudah terbit langsung ditolak (keanggotaan dicek ulang setiap request).
    denied = await client.get("/_t/export", headers=token)
    assert denied.status_code == 403 and denied.json()["code"] == "tenant.access_denied"
    # Login ke tenant itu ditolak; refresh membuang tid.
    relogin = await _login(client, email, tenant_id=str(world.tenant_id))
    assert relogin.status_code == 403
    refreshed = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": login.json()["refresh_token"]}
    )
    assert refreshed.status_code == 200
    after = {"Authorization": f"Bearer {refreshed.json()['access_token']}"}
    assert (await client.get("/_t/export", headers=after)).status_code == 403

    assert (await client.post(f"{API}/{target}/reactivate", headers=headers)).status_code == 200
    ok = await _login(client, email, tenant_id=str(world.tenant_id))
    assert ok.status_code == 200


async def test_non_owner_cannot_suspend_or_reactivate_owner(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    actor, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EDIT])
    _, _, second_owner = await _owner(admin_engine, world.tenant_id)
    headers = await tenant_headers(app, client, actor, email, world.tenant_id)
    for action in ("suspend", "reactivate"):
        r = await client.post(f"{API}/{second_owner}/{action}", headers=headers)
        assert r.status_code == 403 and r.json()["code"] == "permission.denied"
    assert await _status(admin_engine, second_owner) == "active"
    # Memberi/menolak tanpa permission sama sekali.
    plain, plain_email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    h2 = await tenant_headers(app, client, plain, plain_email, world.tenant_id)
    assert (await client.post(f"{API}/{second_owner}/suspend", headers=h2)).status_code == 403


async def test_owner_can_suspend_other_owner_but_not_self(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    owner_user, email, owner_member = await _owner(admin_engine, world.tenant_id)
    first = await _owner_member_of_world(admin_engine, world)
    headers = await tenant_headers(app, client, owner_user, email, world.tenant_id)
    own = await client.post(f"{API}/{owner_member}/suspend", headers=headers)
    assert own.status_code == 403 and own.json()["code"] == "permission.denied"
    assert (await client.post(f"{API}/{first}/suspend", headers=headers)).status_code == 200
    assert await _status(admin_engine, first) == "inactive"
    # Owner nonaktif hanya dapat diaktifkan kembali oleh Owner.
    assert (await client.post(f"{API}/{first}/reactivate", headers=headers)).status_code == 200


async def test_last_active_owner_cannot_be_deactivated(
    world: World, admin_engine: AsyncEngine
) -> None:
    owner_member = await _owner_member_of_world(admin_engine, world)
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(LastOwnerRequired) as exc:
            await services.set_member_status(
                session, actor_id=None, membership_id=owner_member, status="inactive"
            )
        assert exc.value.status_code == 409
        await session.rollback()


async def test_scopes_of_owner_can_only_be_changed_by_owner(
    world: World, admin_engine: AsyncEngine
) -> None:
    actor, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EDIT])
    _, _, owner_member = await _owner(admin_engine, world.tenant_id)
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(PermissionDenied):
            await services.set_scopes(
                session, actor_id=actor, membership_id=owner_member, scopes=[], scope_all=True
            )
        await session.rollback()
    async with tenant_session(admin_engine, world.tenant_id) as session:
        with pytest.raises(PermissionDenied):
            await services.set_member_status(
                session, actor_id=actor, membership_id=owner_member, status="inactive"
            )
        await session.rollback()


async def test_member_status_is_tenant_isolated(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    other = await build_world(admin_engine)
    user, email, *_ = await add_member(admin_engine, other.tenant_id, permissions=[EDIT])
    _, _, target, _ = await add_member(admin_engine, world.tenant_id, permissions=[])
    headers = await tenant_headers(app, client, user, email, other.tenant_id)
    for action in ("suspend", "reactivate"):
        r = await client.post(f"{API}/{target}/{action}", headers=headers)
        assert r.status_code == 404
    assert await _status(admin_engine, target) == "active"
    missing = await client.post(f"{API}/{UUID(int=1)}/suspend", headers=headers)
    assert missing.status_code == 404


async def test_non_owner_cannot_change_status_of_member_with_more_permissions(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    actor, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EDIT])
    _, _, richer, _ = await add_member(admin_engine, world.tenant_id, permissions=[EDIT, EXPORT])
    _, _, equal, _ = await add_member(admin_engine, world.tenant_id, permissions=[EDIT])
    headers = await tenant_headers(app, client, actor, email, world.tenant_id)
    assert (await client.post(f"{API}/{richer}/suspend", headers=headers)).status_code == 403
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE iam_memberships SET status = 'inactive' WHERE id = :m"), {"m": richer}
        )
    r = await client.post(f"{API}/{richer}/reactivate", headers=headers)
    assert r.status_code == 403 and r.json()["code"] == "permission.denied"
    assert await _status(admin_engine, richer) == "inactive"
    # Izin setara/lebih sedikit tetap boleh.
    assert (await client.post(f"{API}/{equal}/suspend", headers=headers)).status_code == 200


async def test_non_owner_cannot_change_status_of_member_outside_own_scope(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    """#194: suspend/aktifkan ulang member di luar scope aktor → 403, juga bila status sudah sama
    (tanpa oracle status); member di dalam scope tetap boleh."""
    x, y = world.company_x, world.company_y
    actor, email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[EDIT], scopes=[services.ScopeSpec(x)]
    )
    _, _, outside, _ = await add_member(
        admin_engine, world.tenant_id, permissions=[], scopes=[services.ScopeSpec(y)]
    )
    _, _, asleep, _ = await add_member(
        admin_engine,
        world.tenant_id,
        permissions=[],
        scopes=[services.ScopeSpec(y)],
        status="inactive",
    )
    _, _, inside, _ = await add_member(
        admin_engine, world.tenant_id, permissions=[], scopes=[services.ScopeSpec(x)]
    )
    headers = await tenant_headers(app, client, actor, email, world.tenant_id)
    for target, action in ((outside, "suspend"), (asleep, "suspend"), (asleep, "reactivate")):
        r = await client.post(f"{API}/{target}/{action}", headers=headers)
        assert r.status_code == 403 and r.json()["code"] == "permission.denied", r.text
    assert await _status(admin_engine, outside) == "active"
    assert await _status(admin_engine, asleep) == "inactive"
    assert (await client.post(f"{API}/{inside}/suspend", headers=headers)).status_code == 200


async def test_suspended_member_cannot_switch_tenant(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    admin_user, admin_email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=[EDIT, EXPORT]
    )
    _, email, target, _ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    headers = await tenant_headers(app, client, admin_user, admin_email, world.tenant_id)
    login = await _login(client, email)
    assert (await client.post(f"{API}/{target}/suspend", headers=headers)).status_code == 200
    denied = await client.post(
        "/api/v1/auth/switch-tenant",
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        json={"tenant_id": str(world.tenant_id)},
    )
    assert denied.status_code == 403 and denied.json()["code"] == "tenant.access_denied"
