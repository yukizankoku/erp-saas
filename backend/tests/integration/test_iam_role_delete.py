# ruff: noqa: F811
"""Hapus role (#271): hanya yang tidak dipakai, dengan batas aktor yang sama seperti mengubahnya."""

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.framework.custom_fields.service import DefinitionUpdate
from app.framework.errors import RecordReferenceInvalid, RoleInUse
from app.modules.approval.errors import FlowInvalid
from app.modules.approval.service import ApprovalService
from app.modules.iam import services
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import (
    World,
    add_member,
    build_world,
    new_user,
    tenant_session,
)
from tests.integration.test_approval import DOC, Setup, act
from tests.integration.test_custom_fields import ADMIN as FIELD_OWNER
from tests.integration.test_custom_fields import CONFIGURE, CustomFieldService, define
from tests.integration.test_custom_fields import scope as field_scope
from tests.integration.test_iam import (  # noqa: F401
    Factory,
    _events,
    app,
    app_session,
    client,
    factory,
    iam_tables,
    world,
)
from tests.integration.test_iam_role_api import (  # noqa: F401
    ADMIN,
    API,
    CREATE,
    VIEW,
    Headers,
    _create,
    _headers,
    auth_tables,
    org_tables,
    owner,
)

DELETE = "iam.role.delete"
V1 = {"If-Match": '"1"'}


async def _delete(
    client: httpx.AsyncClient, headers: Headers, role_id: Any, version: int = 1
) -> httpx.Response:
    return await client.delete(f"{API}/{role_id}", headers=headers | {"If-Match": f'"{version}"'})


def _used_by(response: httpx.Response) -> list[str]:
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "iam.role_in_use"
    assert all(e["msg"] and e["loc"] == ["path", "role_id"] for e in body["errors"])
    return [e["code"] for e in body["errors"]]


async def test_an_unused_role_is_deleted_and_its_name_is_free_again(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    role = await _create(client, owner, name="Musiman", permissions=[VIEW])
    url = f"{API}/{role['id']}"
    assert (await client.delete(url, headers=owner)).status_code == 428
    assert (await _delete(client, owner, role["id"], version=9)).status_code == 409
    response = await _delete(client, owner, role["id"])
    assert response.status_code == 204 and response.content == b""
    assert (await client.get(url, headers=owner)).status_code == 404
    assert (await _delete(client, owner, role["id"], version=2)).status_code == 404
    await _create(client, owner, name="musiman")
    (event,) = await _events(admin_engine, world.tenant_id, "iam.role.deleted")
    assert (event["role_id"], event["name"], event["permissions"]) == (
        role["id"],
        "Musiman",
        [VIEW],
    )


async def test_a_role_held_by_a_member_is_kept_even_when_the_member_is_inactive(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    for status in ("active", "inactive"):
        _, _, member, role = await add_member(
            admin_engine, world.tenant_id, permissions=[VIEW], status=status
        )
        assert _used_by(await _delete(client, owner, role)) == ["member"]
        async with tenant_session(admin_engine, world.tenant_id) as s:
            await services.assign_roles(s, actor_id=None, membership_id=member, role_ids=[])
            await s.commit()
        assert (await _delete(client, owner, role)).status_code == 204


async def test_the_owner_role_cannot_be_deleted(client: httpx.AsyncClient, owner: Headers) -> None:
    roles = (await client.get(API, headers=owner)).json()["items"]
    (target,) = [r for r in roles if r["grants_all"]]
    response = await _delete(client, owner, target["id"], target["version"])
    assert (response.status_code, response.json()["code"]) == (403, "permission.denied")


async def test_a_role_in_an_approval_flow_or_pending_request_is_kept(
    client: httpx.AsyncClient,
    world: World,
    owner: Headers,
    admin_engine: AsyncEngine,
    factory: Factory,
) -> None:
    env = await Setup(admin_engine, factory, world).build()
    env.role_id = role = UUID((await _create(client, owner))["id"])
    await env.flow(big_levels=["user"], small_levels=["role"])
    assert _used_by(await _delete(client, owner, role)) == ["approval"]

    async def set_version(status: str) -> None:
        async with admin_engine.begin() as conn:
            sql = "UPDATE approval_flow_versions SET status = :s WHERE tenant_id = :t"
            await conn.execute(text(sql), {"s": status, "t": world.tenant_id})

    doc = await env.doc(Decimal("1"))
    request = (await env.submit(doc)).request
    assert request is not None
    await set_version("draft")
    assert _used_by(await _delete(client, owner, role)) == ["approval"]
    await set_version("retired")  # hanya dokumen yang masih menunggu
    assert _used_by(await _delete(client, owner, role)) == ["approval"]
    async with admin_engine.begin() as conn:
        sql = "UPDATE approval_requests SET status = 'cancelled' WHERE id = :i"
        await conn.execute(text(sql), {"i": request.id})
    assert (await _delete(client, owner, role)).status_code == 204


async def test_a_role_limiting_an_active_custom_field_is_kept(
    client: httpx.AsyncClient, world: World, owner: Headers, factory: Factory
) -> None:
    role = UUID((await _create(client, owner))["id"])
    for key, limits in (
        ("cost", {"visible_role_ids": [role]}),
        ("note", {"editable_role_ids": [role]}),
    ):
        field = await define(factory, world.tenant_id, key, **limits)
        assert _used_by(await _delete(client, owner, role)) == ["custom_field"]
        async with field_scope(factory, world.tenant_id) as s:
            await CustomFieldService(s).update_definition(
                field,
                DefinitionUpdate(active=False),
                expected_version=1,
                permissions=CONFIGURE,
                audience=FIELD_OWNER,
            )
    assert (await _delete(client, owner, role)).status_code == 204


async def test_references_in_another_tenant_do_not_count(
    client: httpx.AsyncClient,
    world: World,
    owner: Headers,
    admin_engine: AsyncEngine,
    factory: Factory,
) -> None:
    role = UUID((await _create(client, owner))["id"])
    other = (await build_world(admin_engine)).tenant_id
    await define(factory, other, "cost", visible_role_ids=[role])
    assert (await _delete(client, owner, role)).status_code == 204


async def test_all_places_are_reported(
    client: httpx.AsyncClient,
    world: World,
    owner: Headers,
    admin_engine: AsyncEngine,
    factory: Factory,
) -> None:
    env = await Setup(admin_engine, factory, world).build()
    await env.flow(big_levels=["user"], small_levels=["role"])
    await define(factory, world.tenant_id, "cost", visible_role_ids=[env.role_id])
    used = _used_by(await _delete(client, owner, env.role_id))
    assert used == ["member", "approval", "custom_field"]


async def test_limits_of_a_non_owner_match_editing(
    app: Any, client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    tenant = world.tenant_id
    admin = await _headers(app, client, admin_engine, tenant, permissions=[*ADMIN, DELETE])
    editor = await _headers(app, client, admin_engine, tenant)  # tanpa izin hapus
    scoped = await _headers(
        app,
        client,
        admin_engine,
        tenant,
        permissions=[*ADMIN, DELETE],
        scopes=[ScopeSpec(world.company_x)],
    )
    own = await _create(client, owner, name="Kecil", permissions=[VIEW])
    wide = await _create(client, owner, name="Luas", permissions=["org.branch.delete"])
    template = await _create(client, owner, name="Bawaan", permissions=[VIEW])
    async with admin_engine.begin() as conn:
        sql = "UPDATE iam_roles SET template_key = 'khusus' WHERE id = :i"
        await conn.execute(text(sql), {"i": template["id"]})
    *_, outside = await add_member(
        admin_engine, tenant, permissions=[VIEW], scopes=[ScopeSpec(world.company_y)]
    )

    assert (await _delete(client, editor, own["id"])).status_code == 403
    assert (await _delete(client, admin, wide["id"])).status_code == 403
    # Juga dengan versi salah: isi role di luar jangkauan tidak terbaca dari respons.
    assert (await _delete(client, admin, wide["id"], version=9)).status_code == 403
    assert (await _delete(client, scoped, template["id"])).status_code == 403
    assert (await _delete(client, scoped, outside)).status_code == 403  # bukan 409
    assert (await _delete(client, scoped, own["id"])).status_code == 204
    assert (await _delete(client, admin, template["id"])).status_code == 204


async def test_a_deleted_role_cannot_be_given_to_a_member(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    role = UUID((await _create(client, owner))["id"])
    assert (await _delete(client, owner, role)).status_code == 204
    _, _, member, _ = await add_member(admin_engine, world.tenant_id)
    user_id, _ = await new_user(admin_engine)
    async with tenant_session(admin_engine, world.tenant_id) as s:
        with pytest.raises(RecordReferenceInvalid):
            await services.assign_roles(s, actor_id=None, membership_id=member, role_ids=[role])
        with pytest.raises(RecordReferenceInvalid):
            await services.create_membership(s, user_id=user_id, role_ids=[role])


async def test_a_document_is_not_sent_to_a_deleted_role(
    world: World, admin_engine: AsyncEngine, factory: Factory
) -> None:
    env = await Setup(admin_engine, factory, world).build()
    await env.flow(big_levels=["user"], small_levels=["role"])
    doc = await env.doc(Decimal("1"))
    async with admin_engine.begin() as conn:
        sql = "UPDATE iam_roles SET deleted_at = now() WHERE id = :i"
        await conn.execute(text(sql), {"i": env.role_id})
    with pytest.raises(FlowInvalid):
        await env.submit(doc)
    async with act(factory, world.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        flow = await svc.create_flow(DOC, "Company X", company_id=world.company_x)
        version = await svc.create_draft_version(flow.id)
        route = await svc.add_route(version.id, name="Default", priority=1)
        with pytest.raises(FlowInvalid):
            await svc.add_level(
                route.id, level_no=1, name="L1", approver_type="role", role_id=env.role_id
            )


async def test_delete_and_a_new_reference_wait_for_each_other(
    client: httpx.AsyncClient, world: World, owner: Headers, factory: Factory
) -> None:
    role = UUID((await _create(client, owner))["id"])

    async def delete(session: Any) -> None:
        await services.delete_role(
            session, actor_id=world.owner_id, role_id=role, expected_version=1
        )

    async with app_session(factory, world.tenant_id) as writer:  # rujukan lebih dulu
        assert await services.lock_active_roles(writer, {role}) == {role}
        async with app_session(factory, world.tenant_id) as s:
            await s.execute(text("SET LOCAL lock_timeout = '300ms'"))
            await services.edit_role(  # mengubah role tidak ikut menunggu
                s,
                actor_id=world.owner_id,
                role_id=role,
                values={"name": "Baru", "permissions": [VIEW]},
                expected_version=1,
            )
            await s.rollback()
            await s.execute(text("SET LOCAL lock_timeout = '300ms'"))
            with pytest.raises(DBAPIError, match="lock timeout"):
                await delete(s)
            await s.rollback()
        await writer.rollback()

    async with (
        app_session(factory, world.tenant_id) as deleter,
        app_session(factory, world.tenant_id) as writer,
    ):
        await delete(deleter)  # penghapusan lebih dulu, belum commit
        waiting = asyncio.create_task(services.lock_active_roles(writer, {role}))
        done, _ = await asyncio.wait({waiting}, timeout=0.5)
        assert not done
        await deleter.commit()
        assert await waiting == set()
        await writer.rollback()


async def test_role_given_while_the_delete_waits_is_seen(
    world: World, admin_engine: AsyncEngine, factory: Factory
) -> None:
    _, _, member, _ = await add_member(admin_engine, world.tenant_id)
    async with tenant_session(admin_engine, world.tenant_id) as s:
        role = (await services.create_role(s, actor_id=None, name="Baru", permissions=[VIEW])).id
        await s.commit()

    async def delete() -> None:
        async with app_session(factory, world.tenant_id) as s:
            await services.delete_role(s, actor_id=world.owner_id, role_id=role, expected_version=1)

    async with app_session(factory, world.tenant_id) as giving:
        await services.assign_roles(giving, actor_id=None, membership_id=member, role_ids=[role])
        waiting = asyncio.create_task(delete())
        done, _ = await asyncio.wait({waiting}, timeout=0.5)
        assert not done
        await giving.commit()
        with pytest.raises(RoleInUse):
            await waiting
