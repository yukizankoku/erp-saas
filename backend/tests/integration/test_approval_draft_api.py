# ruff: noqa: F811
"""Ubah dan hapus route/jenjang pada draf alur persetujuan (#277, ADR 0018)."""

import asyncio
from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import text

from app.modules.approval.errors import FlowInvalid
from app.modules.approval.role_usage import role_in_approval
from app.modules.approval.service import ApprovalService
from tests.integration.test_approval import act
from tests.integration.test_approval_api import (  # noqa: F401
    API,
    APPROVE,
    BIG,
    CONF,
    VIEW,
    Cast,
    _scoped,
    app,
    auth_tables,
    cast,
    client,
    factory,
    iam_tables,
    org_tables,
    world,
)

CONDITION = {"field": "amount", "op": "gt", "value": "7"}


def _if(row: dict[str, Any]) -> dict[str, str]:
    return {"If-Match": f'"{row["version"]}"'}


async def _patch(
    cast: Cast, kind: str, row: dict[str, Any], body: Any, h: dict[str, str] | None = None
) -> httpx.Response:
    headers = (h or cast.admin_h) | _if(row)
    return await cast.client.patch(f"{API}/{kind}/{row['id']}", json=body, headers=headers)


async def _delete(
    cast: Cast, kind: str, row: dict[str, Any], h: dict[str, str] | None = None
) -> httpx.Response:
    headers = (h or cast.admin_h) | _if(row)
    return await cast.client.delete(f"{API}/{kind}/{row['id']}", headers=headers)


async def _version(cast: Cast, flow_id: UUID, status: str) -> dict[str, Any]:
    r = await cast.client.get(f"{API}/flows/{flow_id}", headers=cast.admin_h)
    (found,) = [v for v in r.json()["versions"] if v["status"] == status]
    return dict(found)


async def _draft(cast: Cast) -> tuple[UUID, dict[str, Any], dict[str, Any]]:
    """(flow, route "Besar" dua jenjang, route default satu jenjang) pada draf salinan."""
    flow_id = await cast.configure()
    version = (await cast.post(cast.admin_h, f"/flows/{flow_id}/versions")).json()
    big, default = version["routes"]
    return flow_id, big, default


def _code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


async def test_a_route_can_be_changed_only_in_a_draft(cast: Cast) -> None:
    flow_id, big, default = await _draft(cast)
    changed = await _patch(cast, "routes", big, {"name": "Sedang", "condition": CONDITION})
    body = changed.json()
    assert changed.status_code == 200 and changed.headers["ETag"] == '"2"'
    assert (body["name"], body["condition"], body["priority"]) == ("Sedang", CONDITION, 10)
    assert len(body["levels"]) == 2
    assert _code(await _patch(cast, "routes", big, {"name": "Basi"})) == (
        409,
        "record.version_conflict",
    )
    published = (await _version(cast, flow_id, "published"))["routes"][0]
    assert (published["name"], published["condition"]["value"]) == ("Besar", "50000000")
    for kind, row in (("routes", published), ("levels", published["levels"][0])):
        locked = (409, "approval.version_immutable")
        assert _code(await _patch(cast, kind, row, {"name": "X"})) == locked
        assert _code(await _delete(cast, kind, row)) == locked
    # Prioritas unik dan tepat satu route default per versi.
    taken = (409, "approval.position_taken")
    assert _code(await _patch(cast, "routes", body, {"priority": default["priority"]})) == taken
    second = await _patch(cast, "routes", body, {"condition": None})
    assert _code(second) == (422, "approval.flow_invalid")
    assert (await _delete(cast, "routes", default)).status_code == 204
    alone = await _patch(cast, "routes", body, {"condition": None, "priority": 99})
    assert (alone.status_code, alone.json()["condition"]) == (200, None)
    draft = await _version(cast, flow_id, "draft")
    assert [r["name"] for r in draft["routes"]] == ["Sedang"]
    async with cast.admin.connect() as conn:
        sql = "SELECT count(*) FROM approval_flow_levels WHERE route_id = :i AND deleted_at IS NULL"
        assert await conn.scalar(text(sql), {"i": default["id"]}) == 0
    async with cast.admin.connect() as conn:  # NULL sungguhan: dipakai indeks unik route default
        sql = "SELECT count(*) FROM approval_flow_routes WHERE id = :i AND condition IS NULL"
        assert await conn.scalar(text(sql), {"i": body["id"]}) == 1


async def test_levels_swap_places_and_close_the_gap(cast: Cast) -> None:
    flow_id, big, _ = await _draft(cast)
    third = {"level_no": 3, "name": "L3", "approver_type": "role", "role_id": str(cast.role_id)}
    path = f"/routes/{big['id']}/levels"
    assert (await cast.post(cast.admin_h, path, third)).status_code == 201
    taken = (409, "approval.position_taken")
    assert _code(await cast.post(cast.admin_h, path, third)) == taken
    first = big["levels"][0]

    async def levels() -> list[dict[str, Any]]:
        draft = await _version(cast, flow_id, "draft")
        return list(next(r for r in draft["routes"] if r["id"] == big["id"])["levels"])

    assert (await _patch(cast, "levels", first, {"level_no": 3})).status_code == 200
    now = await levels()
    assert [(lv["level_no"], lv["name"]) for lv in now] == [(1, "L3"), (2, "L2"), (3, "L1")]
    async with cast.admin.connect() as conn:  # nomor sementara tidak masuk audit
        sql = (
            "SELECT changes->'level_no' FROM audit_log WHERE tenant_id = :t "
            "AND entity_type = 'approval_flow_levels' AND action = 'update'"
        )
        seen = [r[0] for r in await conn.execute(text(sql), {"t": cast.tenant_id})]
    assert len(seen) == 2 and "1000000" not in str(seen)
    assert (await _delete(cast, "levels", now[0])).status_code == 204
    now = await levels()
    assert [(lv["level_no"], lv["name"]) for lv in now] == [(1, "L2"), (2, "L1")]
    stale = first | {"version": 1}
    assert _code(await _delete(cast, "levels", stale)) == (409, "record.version_conflict")
    assert _code(await _patch(cast, "levels", stale, {"level_no": 1}))[0] == 409
    assert [lv["name"] for lv in await levels()] == ["L2", "L1"]  # gagal = tidak ada yang bergeser


async def test_the_approver_is_replaced_as_a_whole(cast: Cast) -> None:
    _, big, _ = await _draft(cast)
    level = big["levels"][0]
    member = {"approver_type": "user", "membership_id": str(cast.director_member)}
    for body, code in (
        ({"role_id": str(cast.role_id)}, "request.invalid"),  # tanpa tipe
        ({"name": None}, "request.invalid"),
        ({"level_no": 0}, "request.invalid"),
        ({"approver_type": "user"}, "approval.flow_invalid"),
        ({**member, "role_id": str(cast.role_id)}, "approval.flow_invalid"),
        ({"approver_type": "role", "role_id": str(uuid4())}, "approval.flow_invalid"),
    ):
        assert _code(await _patch(cast, "levels", level, body)) == (422, code), body
    done = (await _patch(cast, "levels", level, member)).json()
    assert (done["approver_type"], done["approver_role_id"]) == ("user", None)
    assert done["approver_membership_id"] == str(cast.director_member)


async def test_a_replaced_role_is_released_after_publishing(cast: Cast) -> None:
    flow_id, big, default = await _draft(cast)

    async def used() -> bool:
        async with act(cast.factory, cast.tenant_id, cast.admin_user) as s:
            return await role_in_approval(s, cast.role_id)

    request_id, _ = await cast.submit(BIG)
    member = {"approver_type": "user", "membership_id": str(cast.director_member)}
    assert (await _delete(cast, "levels", big["levels"][0])).status_code == 204
    assert (await _patch(cast, "levels", default["levels"][0], member)).status_code == 200
    assert await used()  # masih di versi terbit
    draft = await _version(cast, flow_id, "draft")
    published = await cast.post(cast.admin_h, f"/versions/{draft['id']}/publish")
    assert published.status_code == 200, published.text
    assert await used()  # masih ditunggu dokumen yang sudah diajukan
    # Dokumen berjalan tetap memakai salinannya: penyetuju lama yang memutuskan.
    path = f"/requests/{request_id}/approve"
    assert (await cast.post(cast.mgr1_h, path, {"expected_level": 1})).status_code == 200
    assert (await cast.post(cast.submitter_h, f"/requests/{request_id}/cancel")).status_code == 200
    assert not await used()


async def test_write_access_is_the_same_as_for_adding(cast: Cast) -> None:
    h = cast.admin_h
    flow = {"document_type": "test.approval_doc", "name": "X", "company_id": None}
    flow["company_id"] = str(cast.world.company_x)
    flow_id = (await cast.post(h, "/flows", flow)).json()["id"]
    version = (await cast.post(h, f"/flows/{flow_id}/versions")).json()
    path = f"/versions/{version['id']}/routes"
    route = (await cast.post(h, path, {"name": "D", "priority": 1})).json()
    body = {"level_no": 1, "name": "L", "approver_type": "role", "role_id": str(cast.role_id)}
    level = (await cast.post(h, f"/routes/{route['id']}/levels", body)).json()
    other = await _scoped(cast, cast.world.company_y, [VIEW, CONF, APPROVE])
    _, wide, _ = await _draft(cast)  # alur seluruh tenant: butuh scope penuh
    for kind, row, tenant_wide in (
        ("routes", route, wide),
        ("levels", level, wide["levels"][0]),
    ):
        for headers, target, status in (
            (cast.stranger_h, row, 403),  # tanpa `configure`
            (other, row, 404),
            (other, tenant_wide, 403),
        ):
            assert (await _patch(cast, kind, target, {"name": "Z"}, headers)).status_code == status
            assert (await _delete(cast, kind, target, headers)).status_code == status
        url = f"{API}/{kind}/{row['id']}"
        assert (await cast.client.patch(url, json={"name": "Z"}, headers=h)).status_code == 428
        assert (await cast.client.delete(url, headers=h)).status_code == 428


async def test_editing_waits_for_a_publish_in_progress(cast: Cast) -> None:
    """Terbit dan ubah bersamaan: yang kalah melihat versi yang sudah terkunci."""
    flow_id, big, _ = await _draft(cast)
    draft = await _version(cast, flow_id, "draft")
    async with act(cast.factory, cast.tenant_id, cast.admin_user) as s:
        await ApprovalService(s).publish(UUID(draft["id"]))
        edit = asyncio.create_task(_patch(cast, "levels", big["levels"][0], {"name": "Telat"}))
        await asyncio.sleep(0.3)
        assert not edit.done()
        await s.commit()
    assert _code(await edit) == (409, "approval.version_immutable")


async def test_an_incomplete_draft_still_cannot_be_published(cast: Cast) -> None:
    flow_id, _, default = await _draft(cast)
    assert (await _delete(cast, "levels", default["levels"][0])).status_code == 204
    draft = await _version(cast, flow_id, "draft")
    path = f"/versions/{draft['id']}/publish"
    assert _code(await cast.post(cast.admin_h, path)) == (422, FlowInvalid.code)
