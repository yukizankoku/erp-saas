# ruff: noqa: F811
"""#260: batas laju tulis `/iam/*` per pengguna, dan guard aktor saat daftar kode kosong."""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.iam.markers import ACCESS_ATTR, PUBLIC
from app.framework.errors import PermissionDenied
from app.modules.iam import rate_limit, services
from app.modules.iam.controllers import router
from tests.integration.iam_helpers import (
    World,
    add_member,
    new_user,
    tenant_headers,
    tenant_session,
)
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import app, client, factory, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

ROLES = "/api/v1/iam/roles"
PERMISSIONS = ["iam.role.view", "iam.role.create"]
# Pencabutan akses: offboarding darurat tidak boleh tertahan 429.
UNLIMITED = {
    ("/members/{membership_id}/suspend", "POST"),
    ("/invitations/{invitation_id}", "DELETE"),
}


def test_every_authenticated_iam_write_route_is_rate_limited() -> None:
    """Meta-test: rute tulis `/iam/*` baru tanpa `LIMIT_IAM_WRITES` = CI merah."""

    def routes(items: list[Any]) -> list[APIRoute]:
        found: list[APIRoute] = []
        for item in items:
            if isinstance(item, APIRoute):
                found.append(item)
            elif inner := getattr(item, "original_router", None):
                found.extend(routes(inner.routes))
        return found

    def calls(dependant: Any) -> list[Any]:
        return [c for d in dependant.dependencies for c in [d.call, *calls(d)]]

    unlimited, writes = set(), 0
    for route in routes(router.routes):
        if not route.methods & {"POST", "PUT", "PATCH", "DELETE"}:
            continue
        used = calls(route.dependant)
        if any(getattr(c, ACCESS_ATTR, None) == PUBLIC for c in used):
            continue  # publik: dibatasi per IP di service
        writes += 1
        if rate_limit.limit_iam_writes not in used:
            unlimited |= {(route.path.removeprefix(router.prefix), m) for m in route.methods}
    assert writes >= 11 and unlimited == UNLIMITED


async def test_iam_writes_are_limited_per_user(
    app: Any,
    client: httpx.AsyncClient,
    world: World,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rate_limit, "IAM_WRITES_PER_USER", (2, 3600))

    async def headers(permissions: list[str]) -> dict[str, str]:
        user_id, email, *_ = await add_member(
            admin_engine, world.tenant_id, permissions=permissions, scope_all=True
        )
        return await tenant_headers(app, client, user_id, email, world.tenant_id)

    first, second = await headers(PERMISSIONS), await headers(PERMISSIONS)
    for name in ("Satu", "Dua"):
        response = await client.post(ROLES, json={"name": name}, headers=first)
        assert response.status_code == 201, response.text
    limited = await client.post(ROLES, json={"name": "Tiga"}, headers=first)
    assert limited.status_code == 429
    assert limited.json()["code"] == "auth.too_many_attempts"
    assert 0 < int(limited.headers["retry-after"]) <= 3600
    # Baca tidak dibatasi; pengguna lain punya jatah sendiri.
    assert (await client.get(ROLES, headers=first)).status_code == 200
    other = await client.post(ROLES, json={"name": "Tiga"}, headers=second)
    assert other.status_code == 201, other.text
    # Permintaan yang ditolak izin pun dihitung.
    viewer = await headers(["iam.role.view"])
    statuses = [
        (await client.post(ROLES, json={"name": "Empat"}, headers=viewer)).status_code
        for _ in range(3)
    ]
    assert statuses == [403, 403, 429]


Writer = Callable[[AsyncSession], Awaitable[object]]


@pytest.mark.parametrize("actor", ["outsider", "inactive_member", "inactive_user", "no_permission"])
async def test_writers_verify_the_actor_even_without_permission_codes(
    actor: str, world: World, admin_engine: AsyncEngine
) -> None:
    """Dipanggil langsung di service: daftar kode kosong bukan berarti tanpa cek."""
    tenant = world.tenant_id
    held = ["iam.role.create", "iam.role.edit"]
    if actor == "outsider":
        actor_id = (await new_user(admin_engine))[0]
    else:
        actor_id = (
            await add_member(
                admin_engine,
                tenant,
                permissions=[] if actor == "no_permission" else held,
                status="inactive" if actor == "inactive_member" else "active",
            )
        )[0]
    if actor == "inactive_user":
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE users SET is_active = false WHERE id = :u"), {"u": actor_id}
            )
    role_id = (await add_member(admin_engine, tenant, permissions=[]))[3]
    assert role_id is not None
    writers: list[Writer] = [
        lambda s: services.create_role(s, actor_id=actor_id, name="Kosong"),
        lambda s: services.update_role(
            s, actor_id=actor_id, role_id=role_id, values={"name": "Ganti"}
        ),
        lambda s: services.set_role_permissions(
            s, actor_id=actor_id, role_id=role_id, permissions=[]
        ),
    ]
    for write in writers:
        async with tenant_session(admin_engine, tenant) as session:
            with pytest.raises(PermissionDenied):
                await write(session)


async def test_empty_code_list_still_requires_an_active_membership(
    world: World, admin_engine: AsyncEngine
) -> None:
    member = (await add_member(admin_engine, world.tenant_id))[0]
    outsider = (await new_user(admin_engine))[0]
    async with tenant_session(admin_engine, world.tenant_id) as session:
        await services._guard_within_actor(session, member, [])
        await services._guard_within_actor(session, world.owner_id, [])
        with pytest.raises(PermissionDenied):
            await services._guard_within_actor(session, outsider, [])


async def test_adding_role_permissions_also_requires_role_edit(
    world: World, admin_engine: AsyncEngine
) -> None:
    """Memegang kode yang ditambahkan saja tidak cukup untuk mengubah role."""
    tenant, code = world.tenant_id, "org.company.view"
    actor = (await add_member(admin_engine, tenant, permissions=[code], scope_all=True))[0]
    role_id = (await add_member(admin_engine, tenant, permissions=[]))[3]
    assert role_id is not None
    async with tenant_session(admin_engine, tenant) as session:
        with pytest.raises(PermissionDenied):
            await services.set_role_permissions(
                session, actor_id=actor, role_id=role_id, permissions=[code]
            )
