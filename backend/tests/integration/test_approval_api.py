# ruff: noqa: F811
"""API HTTP `/api/v1/approval/*` (PostgreSQL+RLS): konfigurasi -> submit (service) -> inbox -> aksi.

Isolasi lintas-tenant per rute diuji harness (`tests/isolation/specs.py`); di sini fungsional.
"""

from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.approval import service as approval_service
from app.modules.approval.models import ApprovalRequest
from app.modules.approval.service import ApprovalService
from app.modules.iam import services as iam
from app.modules.iam.services import ScopeSpec
from app.modules.notifications.models import Notification
from tests.integration.iam_helpers import World, add_member, new_user, tenant_headers
from tests.integration.models import (
    DOC_VIEW,
    ApprovalDoc,
    ApprovalDocBRepository,
    ApprovalDocRepository,
)
from tests.integration.test_approval import DOC, Factory, act, adm
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/approval"
VIEW, APPROVE, CONF = "core.approval.view", "core.approval.approve", "core.approval.configure"
BIG = Decimal("50000001")
DOC_B = "test.approval_doc_b"


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None, org_tables: None) -> Factory:
    return session_factory


class Cast:
    """Satu tenant: admin konfigurasi, pengaju, dua manager (role), direktur, orang luar."""

    async def build(
        self, app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World
    ) -> "Cast":
        self.admin, self.app, self.client, self.world = admin, app, client, world
        self.tenant_id = world.tenant_id
        self.admin_user, self.admin_h = await self.member([VIEW, CONF])
        self.submitter, self.submitter_h = await self.member([VIEW])
        self.mgr1, self.mgr1_h, _, role = await self.member([VIEW, APPROVE], full=True)
        assert role is not None
        self.role_id = role
        self.mgr2, self.mgr2_h = await self.role_member(role)
        self.director, self.director_h, self.director_member, _ = await self.member(
            [VIEW, APPROVE], full=True
        )
        self.stranger, self.stranger_h = await self.member([VIEW, APPROVE])
        return self

    async def member(self, perms: list[str], *, full: bool = False) -> Any:
        user_id, email, member_id, role_id = await add_member(
            self.admin, self.tenant_id, permissions=perms, scope_all=True
        )
        h = await tenant_headers(self.app, self.client, user_id, email, self.tenant_id)
        return (user_id, h, member_id, role_id) if full else (user_id, h)

    async def role_member(self, role_id: UUID, *scopes: ScopeSpec) -> tuple[UUID, dict[str, str]]:
        user_id, email = await new_user(self.admin)
        async with adm(self.admin, self.tenant_id) as s:
            member = await iam.create_membership(
                s, user_id=user_id, scope_all=not scopes, role_ids=[role_id]
            )
            if scopes:
                await iam.set_scopes(s, actor_id=None, membership_id=member.id, scopes=scopes)
            await s.commit()
        return user_id, await tenant_headers(self.app, self.client, user_id, email, self.tenant_id)

    async def post(self, h: dict[str, str], path: str, body: Any = None) -> httpx.Response:
        return await self.client.post(f"{API}{path}", json=body, headers=h)

    async def configure(self) -> UUID:
        """Flow lewat HTTP: > 50 jt = role lalu direktur; selain itu = role saja."""
        h = self.admin_h
        flow = (await self.post(h, "/flows", {"document_type": DOC, "name": "PO"})).json()
        version = (await self.post(h, f"/flows/{flow['id']}/versions")).json()
        big_cond = {"field": "amount", "op": "gt", "value": "50000000"}
        big = (
            await self.post(
                h,
                f"/versions/{version['id']}/routes",
                {"name": "Besar", "priority": 10, "condition": big_cond},
            )
        ).json()
        default = (
            await self.post(h, f"/versions/{version['id']}/routes", {"name": "D", "priority": 99})
        ).json()
        role = {"approver_type": "role", "role_id": str(self.role_id)}
        user = {"approver_type": "user", "membership_id": str(self.director_member)}
        for route, levels in ((big, [role, user]), (default, [role])):
            for no, spec in enumerate(levels, start=1):
                r = await self.post(
                    h, f"/routes/{route['id']}/levels", {"level_no": no, "name": f"L{no}", **spec}
                )
                assert r.status_code == 201, r.text
        published = await self.post(h, f"/versions/{version['id']}/publish")
        assert published.status_code == 200, published.text
        return UUID(flow["id"])

    async def submit(
        self,
        amount: Decimal,
        creator: UUID | None = None,
        company: UUID | None = None,
        branch: UUID | None = None,
    ) -> tuple[UUID, UUID]:
        who = creator or self.submitter
        async with act(self.factory, self.tenant_id, who) as s:
            doc = await ApprovalDocRepository(s).create(
                {
                    "number": f"PO-{uuid4().hex[:6]}",
                    "company_id": company or self.world.company_x,
                    "branch_id": branch,
                    "total_amount": amount,
                }
            )
            await s.commit()
        async with act(self.factory, self.tenant_id, who) as s:
            outcome = await ApprovalService(s).submit(DOC, doc.id)
            await s.commit()
        assert outcome.request is not None
        return outcome.request.id, doc.id


@pytest.fixture
async def cast(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    factory: Factory,
) -> Cast:
    c = Cast()
    c.factory = factory
    return await c.build(app, client, admin_engine, world)


async def _status(cast: Cast, doc_id: UUID) -> str:
    async with act(cast.factory, cast.tenant_id, cast.admin_user) as s:
        row = await ApprovalDocRepository(s).get(doc_id)
        assert row is not None
        return row.approval_status


async def test_config_permissions_and_detail(cast: Cast) -> None:
    c = cast.client
    assert (await c.get(f"{API}/flows")).status_code == 401
    body = {"document_type": DOC, "name": "PO"}
    assert (await cast.post(cast.submitter_h, "/flows", body)).status_code == 403  # view saja
    flow_id = await cast.configure()
    listing = (await c.get(f"{API}/flows", headers=cast.submitter_h)).json()
    assert [f["id"] for f in listing["items"]] == [str(flow_id)]
    detail = (await c.get(f"{API}/flows/{flow_id}", headers=cast.submitter_h)).json()
    version = detail["versions"][0]
    assert version["status"] == "published" and len(version["routes"]) == 2
    assert sorted(len(r["levels"]) for r in version["routes"]) == [1, 2]
    # duplikat flow = 409; jenis dokumen tak dikenal / body liar = 422; publish ulang = 409
    twice = await cast.post(cast.admin_h, "/flows", body)
    assert (twice.status_code, twice.json()["code"]) == (409, "approval.flow_exists")
    bad = await cast.post(cast.admin_h, "/flows", {"document_type": "x.y", "name": "N"})
    assert (bad.status_code, bad.json()["code"]) == (422, "approval.document_type_unknown")
    assert (await cast.post(cast.admin_h, "/flows", {**body, "zzz": 1})).status_code == 422
    again = await cast.post(cast.admin_h, f"/versions/{version['id']}/publish")
    assert (again.status_code, again.json()["code"]) == (409, "approval.version_immutable")
    missing = await c.get(f"{API}/flows/{uuid4()}", headers=cast.admin_h)
    assert missing.status_code == 404


async def test_big_amount_needs_two_levels_via_inbox(cast: Cast) -> None:
    await cast.configure()
    big_req, big_doc = await cast.submit(BIG)
    small_req, small_doc = await cast.submit(Decimal("50000000"))
    c = cast.client

    box = (await c.get(f"{API}/inbox", headers=cast.mgr1_h)).json()
    assert {i["id"] for i in box["items"]} == {str(big_req), str(small_req)}
    assert all(i["current_level"] == 1 and i["document_label"] for i in box["items"])
    assert {i["submitted_by_name"] for i in box["items"]} == {"U"}
    for h in (cast.submitter_h, cast.stranger_h, cast.director_h):  # bukan approver level 1
        assert (await c.get(f"{API}/inbox", headers=h)).json()["items"] == []
    page = (await c.get(f"{API}/inbox", params={"page_size": 1}, headers=cast.mgr1_h)).json()
    assert len(page["items"]) == 1 and page["has_more"] is True

    done = await cast.post(cast.mgr1_h, f"/requests/{small_req}/approve", {"expected_level": 1})
    assert done.status_code == 200 and done.json()["document_status"] == "approved"
    assert await _status(cast, small_doc) == "approved"

    step = await cast.post(
        cast.mgr2_h, f"/requests/{big_req}/approve", {"expected_level": 1, "comment": "ok"}
    )
    assert step.json()["document_status"] == "pending" and step.json()["current_level"] == 2
    # mgr1 sudah di level 1 -> tidak lagi di inbox mgr; kini inbox direktur
    assert (await c.get(f"{API}/inbox", headers=cast.mgr1_h)).json()["items"] == []
    inbox = (await c.get(f"{API}/inbox", headers=cast.director_h)).json()
    assert [i["id"] for i in inbox["items"]] == [str(big_req)]
    stale = await cast.post(cast.director_h, f"/requests/{big_req}/approve", {"expected_level": 1})
    assert (stale.status_code, stale.json()["code"]) == (409, "approval.stale_level")
    final = await cast.post(cast.director_h, f"/requests/{big_req}/approve", {"expected_level": 2})
    assert final.json()["document_status"] == "approved"
    assert await _status(cast, big_doc) == "approved"
    again = await cast.post(cast.director_h, f"/requests/{big_req}/approve", {"expected_level": 2})
    assert (again.status_code, again.json()["code"]) == (409, "approval.not_pending")

    viewer = (await cast.member([VIEW, DOC_VIEW]))[1]
    detail = (await c.get(f"{API}/requests/{big_req}", headers=viewer)).json()
    assert detail["status"] == "approved" and len(detail["levels"]) == 2
    # Sudah keluar dari inbox: nama dan tautan dokumennya tetap ada di detail (#327).
    assert (detail["document_label"], detail["link"]) == (
        inbox["items"][0]["document_label"],
        inbox["items"][0]["link"],
    )
    assert [a["action"] for a in detail["actions"]] == ["submit", "approve", "approve"]
    assert "membership_id" not in str(detail["levels"])
    hist = await c.get(
        f"{API}/history",
        params={"document_type": DOC, "document_id": str(big_doc)},
        headers=viewer,
    )
    assert [a["action"] for a in hist.json()["actions"]] == ["submit", "approve", "approve"]


async def test_reject_requires_reason_and_denies_non_approver(cast: Cast) -> None:
    await cast.configure()
    req, doc = await cast.submit(Decimal("10"))
    path = f"/requests/{req}/reject"
    for reason in ("", "  ", "ab"):
        r = await cast.post(cast.mgr1_h, path, {"expected_level": 1, "reason": reason})
        assert (r.status_code, r.json()["code"]) == (422, "approval.reason_required")
    assert (await cast.post(cast.mgr1_h, path, {"expected_level": 1})).status_code == 422
    # permission approve diperlukan (submitter hanya view); bukan approver sah = 403
    assert (
        await cast.post(cast.submitter_h, path, {"expected_level": 1, "reason": "xyz"})
    ).status_code == 403
    denied = await cast.post(cast.stranger_h, path, {"expected_level": 1, "reason": "alasan"})
    assert (denied.status_code, denied.json()["code"]) == (403, "approval.not_approver")
    assert (
        await cast.post(cast.stranger_h, f"/requests/{req}/approve", {"expected_level": 1})
    ).status_code == 403
    assert await _status(cast, doc) == "pending"
    ok = await cast.post(cast.mgr1_h, path, {"expected_level": 1, "reason": "harga salah"})
    assert ok.status_code == 200 and ok.json()["document_status"] == "rejected"
    assert await _status(cast, doc) == "rejected"


async def test_return_comment_cancel_and_idempotency(cast: Cast) -> None:
    await cast.configure()
    req, doc = await cast.submit(Decimal("10"))
    c = cast.client
    assert (
        await cast.post(cast.stranger_h, f"/requests/{req}/comment", {"text": "hai"})
    ).status_code == 403
    assert (
        await cast.post(cast.mgr1_h, f"/requests/{req}/comment", {"text": ""})
    ).status_code == 422
    ok = await cast.post(cast.submitter_h, f"/requests/{req}/comment", {"text": "mohon cepat"})
    assert ok.status_code == 200
    # hanya pengaju yang boleh membatalkan
    assert (await cast.post(cast.mgr1_h, f"/requests/{req}/cancel")).status_code == 403
    cancelled = await cast.post(cast.submitter_h, f"/requests/{req}/cancel")
    assert cancelled.json()["request_status"] == "cancelled"
    assert await _status(cast, doc) == "draft"

    req2, doc2 = await cast.submit(Decimal("10"))
    key = str(uuid4())
    h = {**cast.mgr1_h, "Idempotency-Key": key}
    body = {"expected_level": 1, "reason": "perbaiki harga"}
    first = await c.post(f"{API}/requests/{req2}/return", json=body, headers=h)
    assert first.json()["document_status"] == "returned" and first.json()["replayed"] is False
    replay = await c.post(f"{API}/requests/{req2}/return", json=body, headers=h)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert await _status(cast, doc2) == "returned"


async def test_self_approval_denied_and_pending_doc_locked(cast: Cast) -> None:
    await cast.configure()
    # mgr1 (pemegang role approver) membuat & mengajukan sendiri -> tak boleh menyetujui
    req, doc = await cast.submit(Decimal("10"), creator=cast.mgr1)
    r = await cast.post(cast.mgr1_h, f"/requests/{req}/approve", {"expected_level": 1})
    assert (r.status_code, r.json()["code"]) == (403, "approval.self_approval")
    assert (await c_inbox_ids(cast, cast.mgr1_h)) == []
    assert (await c_inbox_ids(cast, cast.mgr2_h)) == [str(req)]
    # dokumen menunggu tidak bisa diedit (409) lewat repository
    from app.framework.errors import RecordApprovalPending

    async with act(cast.factory, cast.tenant_id, cast.mgr1) as s:
        repo = ApprovalDocRepository(s)
        row = await s.get(ApprovalDoc, doc)
        assert row is not None
        with pytest.raises(RecordApprovalPending):
            await repo.update(doc, {"title": "x"}, expected_version=row.version)


async def c_inbox_ids(cast: Cast, h: dict[str, str]) -> list[str]:
    body = (await cast.client.get(f"{API}/inbox", headers=h)).json()
    return [i["id"] for i in body["items"]]


async def test_history_requires_visible_document(cast: Cast) -> None:
    await cast.configure()
    _, doc = await cast.submit(Decimal("10"))
    params = {"document_type": DOC, "document_id": str(doc)}
    c = cast.client
    assert (await c.get(f"{API}/history", params=params)).status_code == 401
    viewer = (await cast.member([VIEW, DOC_VIEW]))[1]
    ok = await c.get(f"{API}/history", params=params, headers=viewer)
    assert ok.status_code == 200  # view + izin lihat datanya + dokumen terlihat (scope penuh)
    missing = {**params, "document_id": str(uuid4())}
    none = await c.get(f"{API}/history", params=missing, headers=viewer)
    assert none.status_code == 404
    # Tanpa izin lihat jenis datanya: 403 yang sama untuk dokumen yang ada maupun tidak (#310).
    for query in (params, missing):
        denied = await c.get(f"{API}/history", params=query, headers=cast.stranger_h)
        assert denied.status_code == 403
    unknown = await c.get(
        f"{API}/history", params={**params, "document_type": "no.such"}, headers=cast.stranger_h
    )
    assert unknown.status_code == 422
    # approve tanpa view tidak cukup untuk riwayat
    approve_only = await cast.member([APPROVE])
    assert (
        await c.get(f"{API}/history", params=params, headers=approve_only[1])
    ).status_code == 403


async def test_a_request_is_shown_to_those_involved_or_allowed_to_see_the_document(
    cast: Cast,
) -> None:
    await cast.configure()
    req, _ = await cast.submit(Decimal("10"))
    viewer = (await cast.member([VIEW, DOC_VIEW]))[1]

    async def seen() -> list[int]:
        people = (viewer, cast.submitter_h, cast.mgr1_h, cast.mgr2_h, cast.admin_h, cast.stranger_h)
        url = f"{API}/requests/{req}"
        return [(await cast.client.get(url, headers=h)).status_code for h in people]

    assert await seen() == [200, 200, 200, 200, 200, 404]
    said = await cast.post(cast.mgr2_h, f"/requests/{req}/comment", {"text": "sudah dicek"})
    done = await cast.post(cast.mgr1_h, f"/requests/{req}/approve", {"expected_level": 1})
    assert (said.status_code, done.status_code) == (200, 200), done.text
    # Selesai: semua butuh izin lihat datanya, juga yang pernah bertindak.
    assert await seen() == [200, 404, 404, 404, 404, 404]


async def _scoped(
    cast: Cast, company_id: UUID, perms: list[str], *more: ScopeSpec, whole: bool = True
) -> dict[str, str]:
    scopes = [ScopeSpec(company_id)] if whole else []
    user_id, email, *_ = await add_member(
        cast.admin, cast.tenant_id, permissions=perms, scopes=[*scopes, *more]
    )
    return await tenant_headers(cast.app, cast.client, user_id, email, cast.tenant_id)


async def test_cross_company_scope_on_configuration(cast: Cast) -> None:
    c = cast.client
    wide = await cast.configure()  # alur tenant-wide
    h = cast.admin_h
    flow_x = (
        await cast.post(
            h,
            "/flows",
            {"document_type": DOC, "name": "X", "company_id": str(cast.world.company_x)},
        )
    ).json()["id"]
    draft_x = (await cast.post(h, f"/flows/{flow_x}/versions")).json()
    route_x = (
        await cast.post(h, f"/versions/{draft_x['id']}/routes", {"name": "D", "priority": 1})
    ).json()
    y = await _scoped(cast, cast.world.company_y, [VIEW, CONF, APPROVE])

    listing = (await c.get(f"{API}/flows", headers=y)).json()
    assert [f["id"] for f in listing["items"]] == [str(wide)]  # alur company X tak terlihat
    assert (await c.get(f"{API}/flows/{flow_x}", headers=y)).status_code == 404
    for path, body in (
        (f"/flows/{flow_x}/versions", None),
        (f"/versions/{draft_x['id']}/routes", {"name": "Z", "priority": 5}),
        (
            f"/routes/{route_x['id']}/levels",
            {"level_no": 1, "name": "L", "approver_type": "role", "role_id": str(cast.role_id)},
        ),
        (f"/versions/{draft_x['id']}/publish", None),
    ):
        assert (await cast.post(y, path, body)).status_code == 404, path
    # company di luar scope atau alur tenant-wide tanpa scope.all = 403
    out = {"document_type": DOC, "name": "Y", "company_id": str(cast.world.company_x)}
    assert (await cast.post(y, "/flows", out)).status_code == 403
    assert (await cast.post(y, "/flows", {"document_type": DOC, "name": "W"})).status_code == 403
    assert (await cast.post(y, f"/flows/{wide}/versions")).status_code == 403
    wide_draft = (await cast.post(h, f"/flows/{wide}/versions")).json()
    assert (await cast.post(y, f"/versions/{wide_draft['id']}/publish")).status_code == 403
    route = wide_draft["routes"][0]["id"]
    level = {"level_no": 9, "name": "L", "approver_type": "role", "role_id": str(cast.role_id)}
    assert (await cast.post(y, f"/routes/{route}/levels", level)).status_code == 403
    # approver id hanya untuk pemegang configure
    seen = (await c.get(f"{API}/flows/{wide}", headers=cast.submitter_h)).json()
    levels = [lv for r in seen["versions"][0]["routes"] for lv in r["levels"]]
    assert levels and all(
        lv["approver_role_id"] is None and lv["approver_membership_id"] is None for lv in levels
    )
    full = (await c.get(f"{API}/flows/{wide}", headers=cast.admin_h)).json()
    assert any(lv["approver_role_id"] for r in full["versions"][0]["routes"] for lv in r["levels"])


async def test_cross_company_scope_on_requests(cast: Cast) -> None:
    await cast.configure()
    req, doc = await cast.submit(Decimal("10"))  # dokumen company X
    y = await _scoped(cast, cast.world.company_y, [VIEW, APPROVE, DOC_VIEW])
    c = cast.client
    assert (await c.get(f"{API}/requests/{req}", headers=y)).status_code == 404
    params = {"document_type": DOC, "document_id": str(doc)}
    assert (await c.get(f"{API}/history", params=params, headers=y)).status_code == 404
    assert (await c.get(f"{API}/inbox", headers=y)).json()["items"] == []
    for action, body in (
        ("approve", {"expected_level": 1}),
        ("reject", {"expected_level": 1, "reason": "alasan"}),
        ("comment", {"text": "hai"}),
        ("cancel", None),
    ):
        assert (await cast.post(y, f"/requests/{req}/{action}", body)).status_code == 404, action
    assert await _status(cast, doc) == "pending"


async def test_requests_of_every_company_in_scope_are_listed_and_decided(cast: Cast) -> None:
    """Tanpa `X-Company-Id` (web, #358): semua company dalam scope; header hanya mempersempit."""
    await cast.configure()
    x, y = cast.world.company_x, cast.world.company_y
    req_x, _ = await cast.submit(Decimal("10"))
    req_y, doc_y = await cast.submit(Decimal("10"), company=y)
    c = cast.client

    async def seen(path: str, h: dict[str, str], company: UUID | None = None) -> set[str]:
        extra = {"X-Company-Id": str(company)} if company else {}
        r = await c.get(f"{API}{path}", headers=h | extra)
        assert r.status_code == 200, r.text
        return {i["id"] for i in r.json()["items"]}

    for path, h in (("/inbox", cast.mgr1_h), ("/requests", cast.admin_h)):
        assert await seen(path, h) == {str(req_x), str(req_y)}, path
        assert await seen(path, h, x) == {str(req_x)}, path
        assert await seen(path, h, y) == {str(req_y)}, path
    only_y = await _scoped(cast, y, [VIEW, CONF])
    assert await seen("/requests", only_y) == {str(req_y)}
    assert (await c.get(f"{API}/requests/{req_x}", headers=only_y)).status_code == 404

    # Header company lain menyembunyikan pengajuannya; tanpa header bisa diputuskan.
    body = {"expected_level": 1}
    hidden = await cast.post(
        cast.mgr1_h | {"X-Company-Id": str(x)}, f"/requests/{req_y}/approve", body
    )
    assert (hidden.status_code, await _status(cast, doc_y)) == (404, "pending")
    done = await cast.post(cast.mgr1_h, f"/requests/{req_y}/approve", body)
    assert (done.status_code, await _status(cast, doc_y)) == (200, "approved")


async def test_a_branch_member_without_an_active_company_stays_in_the_branch(cast: Cast) -> None:
    await cast.configure()
    w, c = cast.world, cast.client
    mine, _ = await cast.submit(Decimal("10"), branch=w.branch_a)
    other, doc = await cast.submit(Decimal("10"), branch=w.branch_b)
    none, _ = await cast.submit(Decimal("10"))
    far, _ = await cast.submit(Decimal("10"), company=w.company_y)
    branch = ScopeSpec(w.company_x, branch_id=w.branch_a)
    h = await _scoped(cast, w.company_x, [VIEW, CONF, APPROVE], branch, whole=False)
    listed = (await c.get(f"{API}/requests", headers=h)).json()["items"]
    assert [i["id"] for i in listed] == [str(mine)]
    for req in (other, none, far):
        assert (await c.get(f"{API}/requests/{req}", headers=h)).status_code == 404
        for action, body in (("cancel", {"reason": "macet"}), ("approve", {"expected_level": 1})):
            assert (await cast.post(h, f"/requests/{req}/{action}", body)).status_code == 404
    assert await _status(cast, doc) == "pending"


async def test_only_requests_the_actor_may_decide_count_towards_the_scan_limit(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pengajuan di luar cakupan atau milik sendiri tidak menghabiskan batas periksa (#361)."""
    monkeypatch.setattr(approval_service, "INBOX_SCAN_LIMIT", 2)
    monkeypatch.setattr(approval_service, "INBOX_BATCH", 1)
    await cast.configure()
    w, c = cast.world, cast.client
    for _ in range(3):
        await cast.submit(Decimal("10"), creator=cast.mgr2)
    other = [(await cast.submit(Decimal("10"), branch=w.branch_b))[0] for _ in range(3)]
    mine, _ = await cast.submit(Decimal("10"), branch=w.branch_a)
    _, h = await cast.role_member(cast.role_id, ScopeSpec(w.company_x, branch_id=w.branch_a))
    box = (await c.get(f"{API}/inbox", headers=h)).json()
    assert [i["id"] for i in box["items"]] == [str(mine)]
    assert (box["has_more"], box["truncated"]) == (False, False)
    box = (await c.get(f"{API}/inbox", headers=cast.mgr2_h)).json()
    assert [i["id"] for i in box["items"]] == [str(i) for i in other[:2]]
    assert (box["has_more"], box["truncated"]) == (False, True)


async def test_a_truncated_inbox_says_so(cast: Cast, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval_service, "INBOX_SCAN_LIMIT", 3)
    monkeypatch.setattr(approval_service, "INBOX_BATCH", 2)
    await cast.configure()
    c = cast.client
    reqs = [str((await cast.submit(Decimal("10")))[0]) for _ in range(5)]

    async def box(h: dict[str, str], **params: int) -> tuple[list[str], bool, bool]:
        r = (await c.get(f"{API}/inbox", params=params, headers=h)).json()
        return [i["id"] for i in r["items"]], r["has_more"], r["truncated"]

    # Bukan penyetuju: tidak ada baris, tetapi pemeriksaannya belum tuntas.
    assert await box(cast.stranger_h) == ([], False, True)
    # Halaman penuh sebelum batas: `has_more` saja. Halaman terakhir yang terjangkau: terpotong.
    assert await box(cast.mgr1_h, page_size=2) == (reqs[:2], True, False)
    assert await box(cast.mgr1_h, page_size=2, page=2) == ([reqs[2]], False, True)
    monkeypatch.setattr(approval_service, "INBOX_SCAN_LIMIT", 5)
    assert await box(cast.mgr1_h) == (reqs, False, False)
    assert await box(cast.stranger_h) == ([], False, False)
    # Daftar pengelola tidak memakai batas itu.
    monkeypatch.setattr(approval_service, "INBOX_SCAN_LIMIT", 1)
    listed: list[str] = []
    for page, more in ((1, True), (2, True), (3, False)):
        query = {"page": page, "page_size": 2}
        got = (await c.get(f"{API}/requests", params=query, headers=cast.admin_h)).json()
        listed += [i["id"] for i in got["items"]]
        assert got["has_more"] is more
    assert listed == reqs


async def test_the_scan_limit_reveals_nothing_out_of_reach(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`has_more`/`truncated` hanya menghitung pengajuan yang dokumennya terlihat aktor."""
    monkeypatch.setattr(approval_service, "INBOX_SCAN_LIMIT", 1)
    monkeypatch.setattr(approval_service, "INBOX_BATCH", 1)
    await cast.configure()
    w, c = cast.world, cast.client
    made = [await cast.submit(Decimal("10"), branch=w.branch_a) for _ in range(4)]
    for _ in range(2):
        await cast.submit(Decimal("10"), branch=w.branch_b)
        await cast.submit(Decimal("10"))
    async with cast.admin.begin() as conn:
        gone = [doc for _, doc in made[:2]]
        deleted = sa.update(ApprovalDoc).where(ApprovalDoc.id.in_(gone))
        await conn.execute(deleted.values(deleted_at=sa.func.now()))
        unknown = sa.update(ApprovalRequest).where(ApprovalRequest.id.in_([r for r, _ in made[2:]]))
        await conn.execute(unknown.values(document_type="gone.document"))
    branch = ScopeSpec(w.company_x, branch_id=w.branch_a)
    viewer = await _scoped(cast, w.company_x, [VIEW, CONF, APPROVE], branch, whole=False)
    _, approver = await cast.role_member(cast.role_id, branch)
    for h, path in ((viewer, "inbox"), (viewer, "requests"), (approver, "inbox")):
        for extra in ({}, {"X-Company-Id": str(w.company_x)}):
            page = (await c.get(f"{API}/{path}", params={"page_size": 1}, headers=h | extra)).json()
            assert (page["items"], page["has_more"]) == ([], False)
            assert not page.get("truncated")


async def test_requests_submitted_at_the_same_moment_are_listed_once(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    await cast.configure()
    made = {str((await cast.submit(Decimal("10")))[0]) for _ in range(5)}
    async with cast.admin.begin() as conn:
        await conn.execute(sa.update(ApprovalRequest).values(submitted_at=sa.func.now()))
    for size in (1, 2, 3):
        monkeypatch.setattr(approval_service, "INBOX_BATCH", size)
        box = (await cast.client.get(f"{API}/inbox", headers=cast.mgr1_h)).json()
        assert [i["id"] for i in box["items"]] == sorted(made)


async def test_document_links_name_the_company_of_the_document(cast: Cast) -> None:
    await cast.configure()
    w, c = cast.world, cast.client
    req, doc = await cast.submit(Decimal("10"), company=w.company_y)
    link = f"/test/approval-docs/{doc}?company={w.company_y}"
    for path in ("/inbox", "/requests"):
        h = cast.mgr1_h if path == "/inbox" else cast.admin_h
        assert [i["link"] for i in (await c.get(f"{API}{path}", headers=h)).json()["items"]] == [
            link
        ]
    assert (await c.get(f"{API}/requests/{req}", headers=cast.mgr1_h)).json()["link"] == link
    body = {"expected_level": 1, "reason": "kurang jelas"}
    assert (await cast.post(cast.mgr1_h, f"/requests/{req}/reject", body)).status_code == 200
    async with adm(cast.admin, cast.tenant_id) as s:
        links = await s.scalars(sa.select(Notification.link).where(Notification.link.is_not(None)))
        assert set(links.all()) == {link}


async def test_inbox_requester_name_excludes_non_members(cast: Cast) -> None:
    outsider, _ = await new_user(cast.admin)  # user valid, bukan member tenant ini
    async with adm(cast.admin, cast.tenant_id) as s:
        names = await iam.member_display_names(s, [cast.submitter, outsider])
    assert names == {cast.submitter: "U"}


async def test_detail_history_names_and_non_member_none(cast: Cast) -> None:
    await cast.configure()
    req, doc = await cast.submit(Decimal("10"))
    outsider, _ = await new_user(cast.admin)  # bukan member tenant ini
    out_req, out_doc = await cast.submit(Decimal("10"), creator=outsider)
    c = cast.client
    viewer = (await cast.member([VIEW, DOC_VIEW]))[1]
    detail = (await c.get(f"{API}/requests/{req}", headers=viewer)).json()
    assert detail["submitted_by_name"] == "U"
    assert [a["actor_name"] for a in detail["actions"]] == ["U"]
    params = {"document_type": DOC, "document_id": str(doc)}
    hist = (await c.get(f"{API}/history", params=params, headers=viewer)).json()
    assert [a["actor_name"] for a in hist["actions"]] == ["U"]
    odetail = (await c.get(f"{API}/requests/{out_req}", headers=cast.admin_h)).json()
    assert odetail["submitted_by_name"] is None
    assert [a["actor_name"] for a in odetail["actions"]] == [None]
    oparams = {"document_type": DOC, "document_id": str(out_doc)}
    ohist = (await c.get(f"{API}/history", params=oparams, headers=viewer)).json()
    assert [a["actor_name"] for a in ohist["actions"]] == [None]


async def test_inbox_document_type_filter_and_paging(cast: Cast) -> None:
    await cast.configure()
    ids = {str((await cast.submit(Decimal("10")))[0]) for _ in range(3)}
    c, h = cast.client, cast.mgr1_h
    url = f"{API}/inbox"
    seen: list[str] = []
    for page in (1, 2):
        body = (
            await c.get(url, params={"document_type": DOC, "page": page, "page_size": 2}, headers=h)
        ).json()
        assert body["has_more"] is (page == 1)
        seen += [i["id"] for i in body["items"]]
    assert set(seen) == ids and len(seen) == 3
    none = (await c.get(url, params={"document_type": "no.such"}, headers=h)).json()
    assert none["items"] == [] and none["has_more"] is False
    too_long = await c.get(url, params={"document_type": "x" * 101}, headers=h)
    assert too_long.status_code == 422


async def test_inbox_document_type_filter_mixed_types(cast: Cast) -> None:
    await cast.configure()
    h = cast.admin_h
    flow = (await cast.post(h, "/flows", {"document_type": DOC_B, "name": "B"})).json()
    version = (await cast.post(h, f"/flows/{flow['id']}/versions")).json()
    route = (
        await cast.post(h, f"/versions/{version['id']}/routes", {"name": "D", "priority": 99})
    ).json()
    level = {"level_no": 1, "name": "L1", "approver_type": "role", "role_id": str(cast.role_id)}
    assert (await cast.post(h, f"/routes/{route['id']}/levels", level)).status_code == 201
    assert (await cast.post(h, f"/versions/{version['id']}/publish")).status_code == 200

    a_id, _ = await cast.submit(Decimal("10"))
    async with act(cast.factory, cast.tenant_id, cast.submitter) as s:
        doc = await ApprovalDocBRepository(s).create(
            {"number": f"B-{uuid4().hex[:6]}", "company_id": cast.world.company_x}
        )
        await s.commit()
    async with act(cast.factory, cast.tenant_id, cast.submitter) as s:
        outcome = await ApprovalService(s).submit(DOC_B, doc.id)
        await s.commit()
    assert outcome.request is not None
    b_id = outcome.request.id

    async def ids(**params: str) -> set[str]:
        r = await cast.client.get(f"{API}/inbox", params=params, headers=cast.mgr1_h)
        assert r.status_code == 200
        return {i["id"] for i in r.json()["items"]}

    assert await ids() == {str(a_id), str(b_id)}
    assert await ids(document_type=DOC) == {str(a_id)}
    assert await ids(document_type=DOC_B) == {str(b_id)}


async def test_route_condition_with_nul_or_reversed_between_is_422(cast: Cast) -> None:
    """#190: nilai kondisi ber-NUL dulu 500 (JSONB menolak \\u0000); batas `between` terbalik tak
    pernah terpenuhi. Keduanya 422 `approval.condition_invalid`, tanpa route tersimpan."""
    h = cast.admin_h
    flow = (await cast.post(h, "/flows", {"document_type": DOC, "name": "PO"})).json()
    version = (await cast.post(h, f"/flows/{flow['id']}/versions")).json()
    path = f"/versions/{version['id']}/routes"
    for cond in (
        {"field": "custom.note", "op": "eq", "value": "a\x00b"},
        {"field": "custom.note", "op": "in", "value": ["ok", "\x00"]},
        {"field": "amount", "op": "between", "value": ["100", "1"]},
    ):
        r = await cast.post(h, path, {"name": "R", "priority": 10, "condition": cond})
        assert (r.status_code, r.json()["code"]) == (422, "approval.condition_invalid"), r.text
    ok = await cast.post(
        h,
        path,
        {
            "name": "R",
            "priority": 10,
            "condition": {"field": "amount", "op": "between", "value": ["1", "1"]},
        },
    )
    assert ok.status_code == 201, ok.text
    # Teks bebas lain ber-NUL juga 422 (validasi schema), bukan 500 dari PostgreSQL.
    assert (await cast.post(h, path, {"name": "a\x00b", "priority": 20})).status_code == 422
    inbox = await cast.client.get(
        f"{API}/inbox", params={"document_type": "a\x00"}, headers=cast.admin_h
    )
    assert inbox.status_code == 422, inbox.text
