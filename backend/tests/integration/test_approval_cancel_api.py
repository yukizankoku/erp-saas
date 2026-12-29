# ruff: noqa: F811
"""Pembatalan oleh pengelola alur & daftar semua yang menunggu (#16, Keputusan PO 29 Des 2026)."""

from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import text

from tests.integration.iam_helpers import World  # noqa: F401
from tests.integration.models import DOC_VIEW
from tests.integration.test_approval import DOC
from tests.integration.test_approval_api import (  # noqa: F401
    API,
    BIG,
    CONF,
    VIEW,
    Cast,
    _scoped,
    _status,
    cast,
    factory,
)
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401


async def _notified(cast: Cast, event: str) -> list[UUID]:
    async with cast.admin.connect() as conn:
        rows = await conn.scalars(
            text("SELECT user_id FROM notifications WHERE tenant_id = :t AND event_type = :e"),
            {"t": cast.tenant_id, "e": event},
        )
        return list(rows.all())


async def _suspend(cast: Cast, user_id: UUID) -> None:
    async with cast.admin.begin() as conn:
        await conn.execute(
            text(
                "UPDATE iam_memberships SET status = 'inactive' WHERE tenant_id = :t "
                "AND user_id = :u"
            ),
            {"t": cast.tenant_id, "u": user_id},
        )


async def test_manager_cancels_with_reason(cast: Cast) -> None:
    await cast.configure()
    req, doc = await cast.submit(Decimal("10"))
    path = f"/requests/{req}/cancel"
    # approver & orang luar tanpa izin kelola alur tetap tidak bisa, dengan alasan sekalipun
    for h in (cast.mgr1_h, cast.stranger_h):
        denied = await cast.post(h, path, {"reason": "alasan cukup"})
        assert (denied.status_code, denied.json()["code"]) == (403, "approval.not_approver")
    for body in (None, {}, {"reason": None}, {"reason": "  ab  "}):
        r = await cast.post(cast.admin_h, path, body)
        assert (r.status_code, r.json()["code"]) == (422, "approval.reason_required"), body
    for body in ({"reason": "a\x00bcd"}, {"reason": "x" * 2001}, {"reason": "cukup", "z": 1}):
        assert (await cast.post(cast.admin_h, path, body)).status_code == 422
    assert await _status(cast, doc) == "pending"

    ok = await cast.post(cast.admin_h, path, {"reason": " Approver sudah keluar "})
    assert ok.status_code == 200, ok.text
    assert (ok.json()["request_status"], ok.json()["document_status"]) == ("cancelled", "draft")
    assert await _status(cast, doc) == "draft"
    assert await _notified(cast, "approval.cancelled") == [cast.submitter]

    viewer = (await cast.member([VIEW, DOC_VIEW]))[1]
    detail = (await cast.client.get(f"{API}/requests/{req}", headers=viewer)).json()
    last = detail["actions"][-1]
    assert (last["action"], last["comment"]) == ("cancel", "Approver sudah keluar")
    assert last["actor_user_id"] == str(cast.admin_user)
    async with cast.admin.connect() as conn:
        sql = (
            "SELECT actor_user_id, details->>'comment_len' FROM audit_log WHERE entity_id = :d "
            "AND details->>'approval_action' = 'cancel'"
        )
        assert (await conn.execute(text(sql), {"d": doc})).all() == [(cast.admin_user, "21")]
    again = await cast.post(cast.admin_h, path, {"reason": "sekali lagi"})
    assert (again.status_code, again.json()["code"]) == (409, "approval.not_pending")


async def test_submitter_cancels_without_reason_or_notification(cast: Cast) -> None:
    await cast.configure()
    req, _ = await cast.submit(Decimal("10"))
    ok = await cast.post(cast.submitter_h, f"/requests/{req}/cancel")
    assert ok.json()["document_status"] == "draft"
    req2, _ = await cast.submit(Decimal("10"))
    ok = await cast.post(cast.submitter_h, f"/requests/{req2}/cancel", {"reason": "salah"})
    assert ok.status_code == 200
    viewer = (await cast.member([VIEW, DOC_VIEW]))[1]
    detail = (await cast.client.get(f"{API}/requests/{req2}", headers=viewer)).json()
    assert detail["actions"][-1]["comment"] == "salah"
    assert await _notified(cast, "approval.cancelled") == []


async def test_manager_is_limited_to_own_scope(cast: Cast) -> None:
    await cast.configure()
    req, doc = await cast.submit(Decimal("10"))  # dokumen company X
    other = await _scoped(cast, cast.world.company_y, [VIEW, CONF])
    same = await _scoped(cast, cast.world.company_x, [VIEW, CONF])
    path = f"/requests/{req}/cancel"
    assert (await cast.post(other, path, {"reason": "alasan"})).status_code == 404
    listed = await cast.client.get(f"{API}/requests", headers=other)
    assert listed.status_code == 200 and listed.json()["items"] == []
    assert await _status(cast, doc) == "pending"
    listed = await cast.client.get(f"{API}/requests", headers=same)
    assert [i["id"] for i in listed.json()["items"]] == [str(req)]
    assert (await cast.post(same, path, {"reason": "alasan"})).status_code == 200


async def test_pending_list_shows_stuck_requests(cast: Cast) -> None:
    await cast.configure()
    big, _ = await cast.submit(BIG)
    small, _ = await cast.submit(Decimal("10"))
    c = cast.client
    for h in (cast.submitter_h, cast.mgr1_h):
        assert (await c.get(f"{API}/requests", headers=h)).status_code == 403
        assert (await c.get(f"{API}/inbox", headers=h)).json()["can_manage"] is False
    assert (await c.get(f"{API}/inbox", headers=cast.admin_h)).json()["can_manage"] is True

    async def listed(**params: object) -> dict[str, object]:
        r = await c.get(f"{API}/requests", headers=cast.admin_h, params=params)
        assert r.status_code == 200, r.text
        return dict(r.json())

    page = await listed()
    assert [(i["id"], i["has_approver"]) for i in page["items"]] == [  # type: ignore[attr-defined]
        (str(big), True),
        (str(small), True),
    ]
    assert page["items"][0]["submitted_by_name"] == "U"  # type: ignore[index]
    first = await listed(page_size=1)
    assert len(first["items"]) == 1 and first["has_more"] is True  # type: ignore[arg-type]
    second = await listed(page_size=1, page=2)
    assert [i["id"] for i in second["items"]] == [str(small)]  # type: ignore[attr-defined]
    assert second["has_more"] is False
    assert (await listed(document_type="lain"))["items"] == []
    assert len((await listed(document_type=DOC))["items"]) == 2  # type: ignore[arg-type]

    # level 1 disetujui, lalu satu-satunya approver level 2 nonaktif -> macet
    step = await cast.post(cast.mgr1_h, f"/requests/{big}/approve", {"expected_level": 1})
    assert step.json()["current_level"] == 2
    await _suspend(cast, cast.director)
    # empat mata: mgr2 nonaktif, mgr1 masih sah untuk yang kecil
    await _suspend(cast, cast.mgr2)
    flags = {i["id"]: i["has_approver"] for i in (await listed())["items"]}  # type: ignore[attr-defined]
    assert flags == {str(big): False, str(small): True}


async def test_detail_tells_what_the_caller_can_do(cast: Cast) -> None:
    await cast.configure()
    req, _ = await cast.submit(Decimal("10"))

    async def can(h: dict[str, str]) -> tuple[bool, bool, str | None]:
        d = (await cast.client.get(f"{API}/requests/{req}", headers=h)).json()
        return d["can_decide"], d["can_comment"], d["cancel_as"]

    assert await can(cast.submitter_h) == (False, True, "submitter")
    assert await can(cast.mgr1_h) == (True, True, None)
    assert await can((await cast.member([VIEW, DOC_VIEW]))[1]) == (False, False, None)
    assert await can(cast.admin_h) == (False, False, "manager")
    # approver sah tetapi tanpa izin `approve`: tombol keputusan tidak ditawarkan
    async with cast.admin.begin() as conn:
        sql = "UPDATE iam_roles SET permissions = CAST(:p AS text[]) WHERE id = :r"
        await conn.execute(text(sql), {"p": [VIEW], "r": cast.role_id})
    assert await can(cast.mgr2_h) == (False, True, None)
    assert (
        await cast.post(cast.admin_h, f"/requests/{req}/cancel", {"reason": "alasan"})
    ).status_code == 200
    assert await can((await cast.member([VIEW, CONF, DOC_VIEW]))[1]) == (False, False, None)
    assert (await cast.post(cast.admin_h, f"/requests/{uuid4()}/cancel")).status_code == 404
