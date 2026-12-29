"""Approval engine pada PostgreSQL + RLS (CORE-APV-01..05, 07; ADR 0018 bagian A)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.adapters.jobs import MemoryJobQueue
from app.core.adapters.realtime import MemoryRealtime
from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.approval import (
    UnguardedDocumentWrite,
    engine_transition,
    keep_approval,
    reopen_on_change,
)
from app.framework.errors import (
    ApprovalStatusProtected,
    RecordApprovalPending,
    RecordConflict,
    RecordNotFound,
)
from app.modules.approval import errors as err
from app.modules.approval.models import ApprovalAction, ApprovalFlowLevel, ApprovalRequest
from app.modules.approval.service import ApprovalOutcome, ApprovalService
from app.modules.iam import services as iam
from app.modules.notifications.service import NotificationService
from tests.integration.iam_helpers import World, add_member, build_world, new_user
from tests.integration.models import DOC_VIEW, ApprovalDoc, ApprovalDocRepository
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

Factory = async_sessionmaker[AsyncSession]
DOC = "test.approval_doc"
BIG = Decimal("50000001")
LIMIT = Decimal("50000000")


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None, org_tables: None) -> Factory:  # noqa: F811
    return session_factory


@pytest.fixture
async def world(admin_engine: AsyncEngine, factory: Factory) -> World:
    return await build_world(admin_engine)


@asynccontextmanager
async def act(
    factory: Factory, tenant_id: UUID, user_id: UUID | None, scope: DataScope | None = None
) -> AsyncIterator[AsyncSession]:
    # Konfigurasi alur fail-closed tanpa scope (ADR 0018 B1): default uji = scope penuh tenant.
    async with factory() as session:
        with tenant_context(tenant_id, user_id=user_id, scope=scope or DataScope(all=True)):
            yield session


@asynccontextmanager
async def adm(admin: AsyncEngine, tenant_id: UUID) -> AsyncIterator[AsyncSession]:
    async with AsyncSession(admin) as session:
        with tenant_context(tenant_id):
            yield session


class Setup:
    """Satu tenant: pembuat/pengaju, dua manager (role), direktur (user), flow PO."""

    def __init__(self, admin: AsyncEngine, factory: Factory, world: World) -> None:
        self.admin, self.factory, self.world = admin, factory, world
        self.tenant_id = world.tenant_id

    async def build(self) -> "Setup":
        self.submitter, *_ = await add_member(
            self.admin, self.tenant_id, permissions=[], scope_all=True
        )
        self.mgr1, _, _, self.role_id = await add_member(
            self.admin, self.tenant_id, permissions=[], scope_all=True
        )
        assert self.role_id is not None
        self.mgr2, self.mgr2_member = await self.member_with_role(self.role_id)
        self.director, _, self.director_member, _ = await add_member(
            self.admin, self.tenant_id, permissions=[], scope_all=True
        )
        self.stranger, *_ = await add_member(
            self.admin, self.tenant_id, permissions=[], scope_all=True
        )
        self.mgr1_member = await self.member_id(self.mgr1)
        return self

    async def member_id(self, user_id: UUID) -> UUID:
        async with AsyncSession(self.admin) as s:
            row = await s.execute(
                text("SELECT id FROM iam_memberships WHERE user_id = :u AND tenant_id = :t"),
                {"u": user_id, "t": self.tenant_id},
            )
            return UUID(str(row.scalar_one()))

    async def member_with_role(self, role_id: UUID) -> tuple[UUID, UUID]:
        user_id, _ = await new_user(self.admin)
        async with adm(self.admin, self.tenant_id) as s:
            membership = await iam.create_membership(
                s, user_id=user_id, scope_all=True, role_ids=[role_id]
            )
            member_id = membership.id
            await s.commit()
        return user_id, member_id

    async def flow(
        self, *, big_levels: list[str] | None = None, small_levels: list[str] | None = None
    ) -> UUID:
        """Flow PO: `amount > 50jt` -> big_levels; default -> small_levels. 'role'|'user'."""
        big_levels = big_levels if big_levels is not None else ["role", "user"]
        small_levels = small_levels if small_levels is not None else ["role"]
        async with act(self.factory, self.tenant_id, self.submitter) as s:
            svc = ApprovalService(s)
            flow = await svc.create_flow(DOC, "PO")
            version = await svc.create_draft_version(flow.id)
            big = await svc.add_route(
                version.id,
                name="Besar",
                priority=10,
                condition={"field": "amount", "op": "gt", "value": "50000000"},
            )
            await self._levels(svc, big.id, big_levels)
            default = await svc.add_route(version.id, name="Default", priority=99)
            await self._levels(svc, default.id, small_levels)
            await svc.publish(version.id)
            await s.commit()
            return flow.id

    async def _levels(self, svc: ApprovalService, route_id: UUID, kinds: list[str]) -> None:
        for i, kind in enumerate(kinds, start=1):
            if kind == "role":
                await svc.add_level(
                    route_id, level_no=i, name=f"L{i}", approver_type="role", role_id=self.role_id
                )
            else:
                await svc.add_level(
                    route_id,
                    level_no=i,
                    name=f"L{i}",
                    approver_type="user",
                    membership_id=self.director_member,
                )

    async def doc(
        self, amount: Decimal, creator: UUID | None = None, branch_id: UUID | None = None
    ) -> UUID:
        async with act(self.factory, self.tenant_id, creator or self.submitter) as s:
            doc = await ApprovalDocRepository(s).create(
                {
                    "number": f"PO-{uuid4().hex[:6]}",
                    "company_id": self.world.company_x,
                    "branch_id": branch_id,
                    "total_amount": amount,
                }
            )
            await s.commit()
            return doc.id

    async def submit(self, doc_id: UUID, user: UUID | None = None) -> ApprovalOutcome:
        async with act(self.factory, self.tenant_id, user or self.submitter) as s:
            outcome = await ApprovalService(s).submit(DOC, doc_id)
            await s.commit()
            return outcome

    async def decide(
        self, user: UUID, request_id: UUID, action: str = "approve", **kw: Any
    ) -> ApprovalOutcome:
        async with act(self.factory, self.tenant_id, user) as s:
            svc = ApprovalService(s)
            kw.setdefault("expected_level", 1)
            if action == "approve":
                outcome = await svc.approve(request_id, **kw)
            elif action == "reject":
                outcome = await svc.reject(request_id, **kw)
            else:
                outcome = await svc.return_for_revision(request_id, **kw)
            await s.commit()
            return outcome

    async def dispatch(self, outcome: ApprovalOutcome, user: UUID) -> None:
        async with act(self.factory, self.tenant_id, user) as s:
            notifier = NotificationService(s, MemoryJobQueue(), MemoryRealtime())
            await ApprovalService(s, notifier).dispatch(outcome)
            await s.commit()

    async def doc_status(self, doc_id: UUID) -> str:
        async with AsyncSession(self.admin) as s:
            return str(
                (
                    await s.execute(
                        text("SELECT approval_status FROM rls_test_approval_docs WHERE id = :i"),
                        {"i": doc_id},
                    )
                ).scalar_one()
            )

    async def scalar(self, sql: str, **params: Any) -> Any:
        async with AsyncSession(self.admin) as s:
            return (await s.execute(text(sql), {"t": self.tenant_id, **params})).scalar_one()


@pytest.fixture
async def env(admin_engine: AsyncEngine, factory: Factory, world: World) -> Setup:
    return await Setup(admin_engine, factory, world).build()


# ------------------------------------------------------------------ AC 1: alur bercabang
async def test_branching_by_amount_two_levels_vs_one(env: Setup) -> None:
    await env.flow()
    small = await env.submit(await env.doc(LIMIT))
    big = await env.submit(await env.doc(BIG))
    assert small.request is not None and big.request is not None
    assert (small.request.level_count, big.request.level_count) == (1, 2)
    assert small.request.context_snapshot == {"amount": "50000000.0000"}

    done = await env.decide(env.mgr1, small.request.id)
    assert done.document_status == "approved" and done.request is not None
    assert done.request.status == "approved"
    assert await env.doc_status(small.request.document_id) == "approved"

    step = await env.decide(env.mgr1, big.request.id)
    assert step.document_status == "pending" and step.request is not None
    assert step.request.current_level == 2
    final = await env.decide(env.director, big.request.id, expected_level=2)
    assert final.document_status == "approved"
    assert await env.doc_status(big.request.document_id) == "approved"


# ------------------------------------------------------------------ AC 2: versi (snapshot)
async def test_changing_definition_does_not_affect_running_request(env: Setup) -> None:
    flow_id = await env.flow(big_levels=["role"], small_levels=["role"])
    first = await env.submit(await env.doc(Decimal("10")))
    assert first.request is not None and first.request.level_count == 1

    async with act(env.factory, env.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        draft = await svc.create_draft_version(flow_id)
        assert draft.version_no == 2
        routes = await svc.routes.for_version(draft.id)
        default = next(r for r in routes if r.condition is None)
        await svc.add_level(
            default.id,
            level_no=2,
            name="L2",
            approver_type="user",
            membership_id=env.director_member,
        )
        await svc.publish(draft.id)
        await s.commit()
    # Perbaikan langsung di DB pun tidak memengaruhi instance berjalan (hanya baca snapshot).
    async with env.admin.begin() as conn:
        await conn.execute(text("UPDATE approval_flow_levels SET name = 'diubah'"))

    second = await env.submit(await env.doc(Decimal("10")))
    assert second.request is not None and second.request.level_count == 2
    assert second.request.flow_version_id != first.request.flow_version_id
    done = await env.decide(env.mgr1, first.request.id)  # v1: satu jenjang cukup
    assert done.document_status == "approved"
    assert first.request.route_snapshot[0]["name"] == "L1"
    assert (
        await env.scalar(
            "SELECT count(*) FROM approval_flow_versions "
            "WHERE tenant_id = :t AND status = 'retired'"
        )
        == 1
    )


# ------------------------------------------------------------------ AC 3: dokumen terkunci
async def test_pending_document_cannot_be_edited_or_deleted(env: Setup) -> None:
    await env.flow()
    doc_id = await env.doc(Decimal("10"))
    outcome = await env.submit(doc_id)
    assert outcome.request is not None
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        repo = ApprovalDocRepository(s)
        version = (await repo.get(doc_id)).version  # type: ignore[union-attr]
        with pytest.raises(RecordApprovalPending) as info:
            await repo.update(doc_id, {"title": "x"}, expected_version=version)
        assert info.value.status_code == 409 and info.value.code == "record.approval_pending"
        with pytest.raises(RecordApprovalPending):
            await repo.soft_delete(doc_id, expected_version=version)
        # Lapis kedua: ORM langsung (update & soft delete) ditolak listener before_flush.
        row = await s.get(ApprovalDoc, doc_id)
        assert row is not None
        row.title = "lewat ORM"
        with pytest.raises(RecordApprovalPending):
            await s.flush()
        s.expire_all()
        row = await s.get(ApprovalDoc, doc_id)
        assert row is not None
        from datetime import UTC, datetime

        row.deleted_at = datetime.now(UTC)
        with pytest.raises(RecordApprovalPending):
            await s.flush()
        await s.rollback()

    returned = await env.decide(env.mgr1, outcome.request.id, "return", reason="perbaiki harga")
    assert returned.document_status == "returned"
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        repo = ApprovalDocRepository(s)
        version = (await repo.get(doc_id)).version  # type: ignore[union-attr]
        updated = await repo.update(doc_id, {"title": "sudah diperbaiki"}, expected_version=version)
        assert updated.title == "sudah diperbaiki"
        await s.commit()
    # Ajukan ulang -> instance baru; yang lama tetap `returned`.
    again = await env.submit(doc_id)
    assert again.request is not None and again.request.id != outcome.request.id
    assert again.request.status == "pending"


# ------------------------------------------------------------------ AC 4: audit & notifikasi
async def test_every_action_is_audited_and_notifies(env: Setup) -> None:
    await env.flow(big_levels=["role", "user"])
    doc_id = await env.doc(BIG)
    submitted = await env.submit(doc_id)
    assert submitted.request is not None
    req_id = submitted.request.id
    await env.dispatch(submitted, env.submitter)
    # Penerima approval.requested = pemegang role Manager (bukan pengaju).
    assert await self_notified(env, "approval.requested") == {env.mgr1, env.mgr2}

    async with act(env.factory, env.tenant_id, env.mgr1) as s:
        commented = await ApprovalService(s).comment(req_id, "tolong cek vendor")
        await s.commit()
    await env.dispatch(commented, env.mgr1)
    step = await env.decide(env.mgr1, req_id)
    await env.dispatch(step, env.mgr1)
    assert await self_notified(env, "approval.requested") == {env.mgr1, env.mgr2, env.director}
    final = await env.decide(env.director, req_id, expected_level=2)
    await env.dispatch(final, env.director)
    assert await self_notified(env, "approval.approved") == {env.submitter}
    assert await self_notified(env, "approval.commented") == {env.submitter}

    async with AsyncSession(env.admin) as s:
        audit = (
            await s.execute(
                text(
                    "SELECT action, details->>'approval_action' AS a, details->>'level_no' AS lv, "
                    "actor_user_id FROM audit_log WHERE tenant_id = :t AND entity_type = :e "
                    "AND entity_id = :i AND details ? 'approval_action' ORDER BY occurred_at, id"
                ),
                {"t": env.tenant_id, "e": DOC, "i": doc_id},
            )
        ).all()
    assert [(r.action, r.a) for r in audit] == [
        ("status_change", "submit"),
        ("status_change", "comment"),
        ("approve", "approve"),
        ("approve", "approve"),
    ]
    assert [r.actor_user_id for r in audit] == [env.submitter, env.mgr1, env.mgr1, env.director]
    actions = await env.scalar(
        "SELECT count(*) FROM approval_actions WHERE tenant_id = :t AND request_id = :r", r=req_id
    )
    assert actions == 4
    # Perubahan status dokumen juga terekam otomatis oleh recorder (ADR 0010).
    changes = await env.scalar(
        "SELECT count(*) FROM audit_log WHERE tenant_id = :t AND entity_id = :i "
        "AND entity_type = 'rls_test_approval_docs' AND action = 'update'",
        i=doc_id,
    )
    assert changes >= 2
    history = None
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        history = await ApprovalService(s).history(DOC, doc_id, [DOC_VIEW])
    assert [a.action for a in history] == ["submit", "comment", "approve", "approve"]


async def self_notified(env: Setup, event_type: str) -> set[UUID]:
    async with AsyncSession(env.admin) as s:
        rows = await s.execute(
            text("SELECT user_id FROM notifications WHERE tenant_id = :t AND event_type = :e"),
            {"t": env.tenant_id, "e": event_type},
        )
        return {r.user_id for r in rows}


async def test_reject_and_return_notify_submitter_and_payload_has_no_amount(env: Setup) -> None:
    await env.flow()
    doc_id = await env.doc(BIG)
    sub = await env.submit(doc_id)
    assert sub.request is not None
    rejected = await env.decide(env.mgr1, sub.request.id, "reject", reason="harga tidak wajar")
    assert rejected.document_status == "rejected"
    await env.dispatch(rejected, env.mgr1)
    assert await self_notified(env, "approval.rejected") == {env.submitter}
    payload = await env.scalar(
        "SELECT payload::text FROM notifications WHERE tenant_id = :t AND event_type = :e",
        e="approval.rejected",
    )
    assert "50000001" not in payload and "harga tidak wajar" not in payload
    assert await env.doc_status(doc_id) == "rejected"
    with pytest.raises(err.NotSubmittable):  # rejected final
        await env.submit(doc_id)


# ------------------------------------------------------------------ alasan wajib
@pytest.mark.parametrize("action", ["reject", "return"])
@pytest.mark.parametrize("reason", ["", "  ", "ab", " a "])
async def test_reject_and_return_require_reason(env: Setup, action: str, reason: str) -> None:
    await env.flow()
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    with pytest.raises(err.ReasonRequired) as info:
        await env.decide(env.mgr1, sub.request.id, action, reason=reason)
    assert info.value.status_code == 422 and info.value.code == "approval.reason_required"
    assert await env.doc_status(sub.request.document_id) == "pending"


# ------------------------------------------------------------------ otorisasi
async def test_unauthorized_actors_and_self_approval(env: Setup) -> None:
    await env.flow(small_levels=["role", "role"])
    doc_id = await env.doc(Decimal("1"))
    sub = await env.submit(doc_id)
    assert sub.request is not None
    rid = sub.request.id
    with pytest.raises(err.NotApprover) as info:
        await env.decide(env.stranger, rid)
    assert info.value.status_code == 403
    with pytest.raises(err.NotApprover):
        await env.decide(env.director, rid)  # bukan pemegang role level ini

    # Pengaju memegang role approver -> tetap dilarang (self-approval).
    sub_member = await env.member_id(env.submitter)
    async with adm(env.admin, env.tenant_id) as s:
        await iam.assign_roles(s, actor_id=None, membership_id=sub_member, role_ids=[env.role_id])  # type: ignore[list-item]
        await s.commit()
    with pytest.raises(err.SelfApproval) as info2:
        await env.decide(env.submitter, rid)
    assert info2.value.status_code == 403

    # Pembuat dokumen (bukan pengaju) memegang role -> dilarang juga.
    doc2 = await env.doc(Decimal("1"), creator=env.submitter)
    sub2 = await env.submit(doc2, user=env.mgr2)
    assert sub2.request is not None
    with pytest.raises(err.SelfApproval):
        await env.decide(env.submitter, sub2.request.id)
    with pytest.raises(err.SelfApproval):  # mgr2 = pengaju
        await env.decide(env.mgr2, sub2.request.id)

    # Empat mata: yang sudah approve L1 tidak boleh approve L2.
    await env.decide(env.mgr1, rid)
    with pytest.raises(err.SelfApproval):
        await env.decide(env.mgr1, rid, expected_level=2)
    done = await env.decide(env.mgr2, rid, expected_level=2)
    assert done.document_status == "approved"


async def test_whoever_changed_the_content_cannot_decide_it(env: Setup) -> None:
    async def change(user: UUID, amount: str) -> None:
        async with act(env.factory, env.tenant_id, user) as s:
            repo = ApprovalDocRepository(s)
            row = await repo.get(doc_id)
            assert row is not None
            with reopen_on_change():
                await repo.update(
                    doc_id, {"total_amount": Decimal(amount)}, expected_version=row.version
                )
            await s.commit()

    async def submitted() -> UUID:
        outcome = await env.submit(doc_id)
        assert outcome.request is not None
        await env.dispatch(outcome, env.submitter)
        return outcome.request.id

    await env.flow()
    doc_id = await env.doc(Decimal("1"))
    await change(env.mgr1, "2")
    first = await submitted()  # orang lain yang mengajukan perubahan mgr1
    assert await self_notified(env, "approval.requested") == {env.mgr2}
    with pytest.raises(err.SelfApproval):
        await env.decide(env.mgr1, first)
    async with act(env.factory, env.tenant_id, env.mgr1) as s:
        assert (await ApprovalService(s).inbox(page=1, page_size=9))[0] == []

    # Dikembalikan lalu diubah orang lain: perubahan mgr1 tetap belum pernah disetujui.
    await env.decide(env.mgr2, first, "return", reason="periksa lagi")
    await change(env.submitter, "3")
    second = await submitted()
    with pytest.raises(err.SelfApproval):
        await env.decide(env.mgr1, second)
    assert (await env.decide(env.mgr2, second)).document_status == "approved"

    # Setelah disetujui, hanya perubahan berikutnya yang dihitung: giliran mgr2 yang ditolak.
    # Dibatalkan lalu diajukan ulang tidak menghapus catatannya.
    await change(env.mgr2, "4")
    cancelled = await submitted()
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        await ApprovalService(s).cancel(cancelled)
        await s.commit()
    third = await submitted()
    with pytest.raises(err.SelfApproval):
        await env.decide(env.mgr2, third)
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        ((pending,), _) = await ApprovalService(s).pending(page=1, page_size=9)
        assert pending.has_approver
        repo, row = ApprovalDocRepository(s), await s.get(ApprovalDoc, doc_id)
        assert row is not None and row.approval_editors == [env.mgr2]
        with pytest.raises(ValueError, match="approval_editors"):
            await repo.update(doc_id, {"approval_editors": []}, expected_version=row.version)
        row.approval_editors = []
        with pytest.raises(ApprovalStatusProtected):
            await s.flush()
        await s.rollback()
    assert (await env.decide(env.mgr1, third)).document_status == "approved"


async def test_changes_nobody_reviewed_still_count(env: Setup) -> None:
    """Disetujui otomatis (belum ada alur), atau diubah kode modul: belum ada orang yang menilai."""
    doc_id = await env.doc(Decimal("1"))

    async def change(user: UUID, guard: Any) -> None:
        async with act(env.factory, env.tenant_id, user) as s:
            row = await s.get_one(ApprovalDoc, doc_id)
            with guard(row):
                row.title = f"{row.title}+"
                await s.flush()
            await s.commit()

    await change(env.mgr1, lambda row: reopen_on_change())
    assert (await env.submit(doc_id)).document_status == "approved"
    await change(env.mgr2, keep_approval)
    await change(env.submitter, lambda row: reopen_on_change())
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        row = await s.get_one(ApprovalDoc, doc_id)
        assert row.approval_editors == [env.submitter, env.mgr1, env.mgr2]
    await env.flow()
    sent = await env.submit(doc_id)
    assert sent.request is not None
    for user in (env.mgr1, env.mgr2):
        with pytest.raises(err.SelfApproval):
            await env.decide(user, sent.request.id)


async def test_inactive_member_and_revoked_role_lose_approval_right(env: Setup) -> None:
    await env.flow()
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    async with adm(env.admin, env.tenant_id) as s:
        await iam.set_member_status(
            s, actor_id=None, membership_id=env.mgr1_member, status="inactive"
        )
        await s.commit()
    with pytest.raises(err.NotApprover):
        await env.decide(env.mgr1, sub.request.id)
    async with adm(env.admin, env.tenant_id) as s:
        await iam.assign_roles(s, actor_id=None, membership_id=env.mgr2_member, role_ids=[])
        await s.commit()
    with pytest.raises(err.NotApprover):  # role dicabut -> hak hilang langsung
        await env.decide(env.mgr2, sub.request.id)


async def test_user_approver_must_be_active_and_in_company_scope(env: Setup) -> None:
    await env.flow(big_levels=["user"], small_levels=["user"])
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    # Direktur dibatasi ke company Y saja -> tak punya akses company dokumen (X).
    async with adm(env.admin, env.tenant_id) as s:
        member = await s.get(iam.Membership, env.director_member)
        assert member is not None
        member.scope_all = False
        await iam.set_scopes(
            s,
            actor_id=None,
            membership_id=env.director_member,
            scopes=[iam.ScopeSpec(company_id=env.world.company_y)],
        )
        await s.commit()
    with pytest.raises(err.NotApprover):
        await env.decide(env.director, sub.request.id)


# ------------------------------------------------------------------ konkurensi & idempotensi
async def test_concurrent_approvals_exactly_one_wins(env: Setup) -> None:
    await env.flow(small_levels=["role", "role"])
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    rid = sub.request.id

    async def attempt(user: UUID) -> object:
        try:
            return await env.decide(user, rid)
        except err.ApprovalError as exc:
            return exc

    results = await asyncio.gather(attempt(env.mgr1), attempt(env.mgr2))
    wins = [r for r in results if isinstance(r, ApprovalOutcome)]
    losses = [r for r in results if isinstance(r, err.ApprovalError)]
    assert len(wins) == 1 and len(losses) == 1
    assert losses[0].code == "approval.stale_level" and losses[0].status_code == 409
    assert await env.scalar("SELECT current_level FROM approval_requests WHERE id = :r", r=rid) == 2
    assert (
        await env.scalar(
            "SELECT count(*) FROM approval_actions WHERE request_id = :r AND action = 'approve'",
            r=rid,
        )
        == 1
    )


async def test_stale_expected_level_and_decided_request_conflict(env: Setup) -> None:
    await env.flow()
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    with pytest.raises(err.StaleLevel):
        await env.decide(env.mgr1, sub.request.id, expected_level=2)
    await env.decide(env.mgr1, sub.request.id)
    with pytest.raises(err.NotPending) as info:
        await env.decide(env.mgr2, sub.request.id)
    assert info.value.status_code == 409


async def test_double_submit_yields_single_request(env: Setup) -> None:
    await env.flow()
    doc_id = await env.doc(Decimal("1"))
    first, second = await asyncio.gather(env.submit(doc_id), env.submit(doc_id))
    assert first.request is not None and second.request is not None
    assert first.request.id == second.request.id
    assert [first.replayed, second.replayed].count(True) == 1
    assert (
        await env.scalar(
            "SELECT count(*) FROM approval_requests WHERE tenant_id = :t AND document_id = :d",
            d=doc_id,
        )
        == 1
    )


async def test_idempotency_key_replay_and_mismatch(env: Setup) -> None:
    await env.flow(small_levels=["role", "role"])
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    rid, key = sub.request.id, uuid7()
    first = await env.decide(env.mgr1, rid, idempotency_key=key)
    assert not first.replayed
    again = await env.decide(env.mgr1, rid, idempotency_key=key)  # sudah pindah ke L2
    assert again.replayed and again.notifications == []
    assert (
        await env.scalar(
            "SELECT count(*) FROM approval_actions WHERE request_id = :r AND action = 'approve'",
            r=rid,
        )
        == 1
    )
    with pytest.raises(err.IdempotencyMismatch) as info:
        await env.decide(env.mgr1, rid, "reject", reason="alasan lain", idempotency_key=key)
    assert info.value.status_code == 409
    other = await env.submit(await env.doc(Decimal("1")))
    assert other.request is not None
    with pytest.raises(err.IdempotencyMismatch):  # kunci sama, request lain
        await env.decide(env.mgr1, other.request.id, idempotency_key=key)


# ------------------------------------------------------------------ cabang lain & konfigurasi
async def test_no_matching_flow_auto_approves_with_audit(env: Setup) -> None:
    doc_id = await env.doc(Decimal("1"))
    outcome = await env.submit(doc_id)  # belum ada flow sama sekali
    assert outcome.request is None and outcome.document_status == "approved"
    assert await env.doc_status(doc_id) == "approved"
    detail = await env.scalar(
        "SELECT changes->>'approval' FROM audit_log WHERE tenant_id = :t AND entity_id = :i "
        "AND entity_type = 'rls_test_approval_docs' AND changes ? 'approval'",
        i=doc_id,
    )
    assert detail == "not_required"


async def test_publish_validation_and_immutable_versions(env: Setup) -> None:
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        with pytest.raises(err.DocumentTypeUnknown):
            await svc.create_flow("tidak.ada", "x")
        flow = await svc.create_flow(DOC, "PO")
        version = await svc.create_draft_version(flow.id)
        with pytest.raises(err.FlowInvalid):
            await svc.publish(version.id)  # tanpa route
        route = await svc.add_route(version.id, name="d", priority=1)
        with pytest.raises(err.FlowInvalid):
            await svc.add_route(version.id, name="d2", priority=2)  # dua default
        with pytest.raises(err.ConditionInvalid):
            await svc.add_route(
                version.id,
                name="c",
                priority=3,
                condition={"field": "salary", "op": "eq", "value": "1"},
            )
        with pytest.raises(err.FlowInvalid):
            await svc.publish(version.id)  # route tanpa level
        await svc.add_level(
            route.id, level_no=2, name="L2", approver_type="role", role_id=env.role_id
        )
        with pytest.raises(err.FlowInvalid):
            await svc.publish(version.id)  # level berlubang (mulai dari 2)
        await svc.add_level(route.id, level_no=1, name="L1", approver_type="position", ref="KABAG")
        with pytest.raises(err.ApproverTypeUnavailable):
            await svc.publish(
                version.id
            )  # lubang sudah terisi, tetapi `position` tak punya resolver
        await s.rollback()

    async with act(env.factory, env.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        flow = await svc.create_flow(DOC, "PO")
        version = await svc.create_draft_version(flow.id)
        route = await svc.add_route(version.id, name="d", priority=1)
        await svc.add_level(route.id, level_no=1, name="L1", approver_type="supervisor", ref="1")
        with pytest.raises(err.ApproverTypeUnavailable) as info:
            await svc.publish(version.id)
        assert info.value.status_code == 422
        await s.rollback()

    flow_id = await env.flow()
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        published = await svc.versions.published(flow_id)
        assert published is not None
        with pytest.raises(err.VersionImmutable) as info:
            await svc.add_route(published.id, name="baru", priority=1)
        assert info.value.status_code == 409
        route = (await svc.routes.for_version(published.id))[0]
        with pytest.raises(err.VersionImmutable):
            await svc.add_level(
                route.id, level_no=9, name="x", approver_type="role", role_id=env.role_id
            )
        with pytest.raises(err.VersionImmutable):
            await svc.publish(published.id)


async def test_cancel_and_comment_rules(env: Setup) -> None:
    await env.flow()
    doc_id = await env.doc(Decimal("1"))
    sub = await env.submit(doc_id)
    assert sub.request is not None
    rid = sub.request.id
    async with act(env.factory, env.tenant_id, env.stranger) as s:
        with pytest.raises(err.NotApprover):
            await ApprovalService(s).comment(rid, "halo")
        with pytest.raises(err.NotApprover):
            await ApprovalService(s).cancel(rid)
    async with act(env.factory, env.tenant_id, env.mgr2) as s:
        with pytest.raises(err.CommentInvalid):
            await ApprovalService(s).comment(rid, "  ")
        await ApprovalService(s).comment(rid, "ok")
        await s.commit()
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        out = await ApprovalService(s).cancel(rid)
        await s.commit()
        assert out.document_status == "draft"
        with pytest.raises(err.NotPending):
            await ApprovalService(s).cancel(rid)
    assert await env.doc_status(doc_id) == "draft"
    with pytest.raises(err.NotPending):
        await env.decide(env.mgr1, rid)


# ------------------------------------------------------------------ RLS & hak
TABLES = (
    "approval_flows",
    "approval_flow_versions",
    "approval_flow_routes",
    "approval_flow_levels",
    "approval_requests",
    "approval_actions",
)


async def test_tables_are_isolated_across_tenants(
    env: Setup, admin_engine: AsyncEngine, factory: Factory
) -> None:
    await env.flow()
    sub = await env.submit(await env.doc(BIG))
    assert sub.request is not None
    other = await build_world(admin_engine)
    for table in TABLES:
        async with act(factory, other.tenant_id, None) as s:
            await s.connection()
            assert await s.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table  # noqa: S608
        async with act(factory, env.tenant_id, None) as s:
            await s.connection()
            assert await s.scalar(text(f"SELECT count(*) FROM {table}")) > 0, table  # noqa: S608
        async with factory() as s:  # tanpa konteks tenant: fail-closed
            assert await s.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table  # noqa: S608
    # Request tenant lain = 404; aksi tak berefek.
    async with act(factory, other.tenant_id, uuid4()) as s:
        with pytest.raises(RecordNotFound):
            await ApprovalService(s).approve(sub.request.id, expected_level=1)
        with pytest.raises(RecordNotFound):
            await ApprovalService(s).cancel(sub.request.id)
        # INSERT dengan tenant_id tenant lain ditolak RLS (WITH CHECK).
        with pytest.raises(DBAPIError):
            await s.execute(
                text(
                    "INSERT INTO approval_flows (id, tenant_id, document_type, name, is_active) "
                    "VALUES (:i, :t, 'x', 'bocor', true)"
                ),
                {"i": uuid7(), "t": env.tenant_id},
            )
        await s.rollback()
    assert await env.doc_status(sub.request.document_id) == "pending"


async def test_runtime_role_cannot_update_or_delete_action_log(
    env: Setup, factory: Factory
) -> None:
    await env.flow()
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    for sql in (
        "UPDATE approval_actions SET comment = 'ubah'",
        "DELETE FROM approval_actions",
        "DELETE FROM approval_requests",
        "DELETE FROM approval_flows",
    ):
        async with act(factory, env.tenant_id, env.submitter) as s:
            await s.connection()
            with pytest.raises(DBAPIError):
                await s.execute(text(sql))
            await s.rollback()
    async with act(factory, env.tenant_id, env.submitter) as s:
        rows = (await s.scalars(select(ApprovalAction))).all()
        assert rows and all(isinstance(r, ApprovalAction) for r in rows)
        assert (await s.scalars(select(ApprovalRequest))).all()
        assert (await s.scalars(select(ApprovalFlowLevel))).all()


# ------------------------------------------------------------------ review keamanan putaran 1
async def test_approval_status_is_engine_owned(env: Setup) -> None:
    await env.flow()
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        repo = ApprovalDocRepository(s)
        for bad in ("approved", "pending", "rejected"):
            with pytest.raises(ApprovalStatusProtected) as info:
                await repo.create(
                    {"number": "X", "company_id": env.world.company_x, "approval_status": bad}
                )
            assert info.value.code == "record.approval_status_protected"
        ok = await repo.create({"number": "X", "approval_status": "draft"})
        # update dari draft ke approved lewat repository ditolak
        with pytest.raises(ApprovalStatusProtected):
            await repo.update(ok.id, {"approval_status": "approved"}, expected_version=ok.version)
        # ORM langsung: draft -> approved ditolak listener; objek baru berstatus approved juga.
        ok.approval_status = "approved"
        with pytest.raises(ApprovalStatusProtected):
            await s.flush()
        await s.rollback()
        s.add(ApprovalDoc(number="Y", approval_status="approved"))
        with pytest.raises(ApprovalStatusProtected):
            await s.flush()
        await s.rollback()

    # rejected / returned -> approved ditolak, lewat repository maupun ORM.
    for action in ("reject", "return"):
        doc_id = await env.doc(Decimal("1"))
        sub = await env.submit(doc_id)
        assert sub.request is not None
        await env.decide(env.mgr1, sub.request.id, action, reason="alasan jelas")
        async with act(env.factory, env.tenant_id, env.submitter) as s:
            repo = ApprovalDocRepository(s)
            row = await repo.get(doc_id)
            assert row is not None
            with pytest.raises(ApprovalStatusProtected):
                await repo.update(
                    doc_id, {"approval_status": "approved"}, expected_version=row.version
                )
            row.approval_status = "approved"
            with pytest.raises(ApprovalStatusProtected):
                await s.flush()
            await s.rollback()
        assert await env.doc_status(doc_id) == ("rejected" if action == "reject" else "returned")


async def test_engine_transition_still_rejects_business_edits_on_pending(env: Setup) -> None:
    await env.flow()
    doc_id = await env.doc(Decimal("1"))
    await env.submit(doc_id)
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        row = await s.get(ApprovalDoc, doc_id)
        assert row is not None
        with engine_transition():
            row.total_amount = Decimal("999")  # ubah nominal diam-diam
            with pytest.raises(RecordApprovalPending):
                await s.flush()
        await s.rollback()
        row = await s.get(ApprovalDoc, doc_id)
        assert row is not None
        s.expire(row, ["approval_status"])  # status tak termuat -> fail-closed
        row.title = "x"
        with pytest.raises(RecordApprovalPending):
            await s.flush()
        await s.rollback()


async def test_approved_content_changes_only_through_an_explicit_choice(env: Setup) -> None:
    doc_id = await env.doc(Decimal("1"))
    assert (await env.submit(doc_id)).document_status == "approved"  # belum ada alur
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        repo = ApprovalDocRepository(s)
        row = await repo.get(doc_id)
        assert row is not None
        version = row.version
        with pytest.raises(UnguardedDocumentWrite):
            await repo.update(doc_id, {"title": "x"}, expected_version=version)
        await s.rollback()
        row = await repo.get(doc_id)
        assert row is not None
        with keep_approval(row):
            row = await repo.update(doc_id, {"title": "terbit"}, expected_version=version)
        assert (row.title, row.approval_status, row.version) == ("terbit", "approved", version + 1)
        with reopen_on_change():  # tanpa perubahan nyata persetujuan tetap berlaku
            row = await repo.update(doc_id, {"title": "terbit"}, expected_version=version + 1)
            assert (row.approval_status, row.version) == ("approved", version + 1)
            row = await repo.update(
                doc_id, {"total_amount": Decimal("9")}, expected_version=version + 1
            )
        assert (row.approval_status, row.version) == ("draft", version + 2)
        await s.commit()
    assert await env.doc_status(doc_id) == "draft"


async def test_approved_document_can_be_deleted_and_keeps_its_status(env: Setup) -> None:
    doc_id = await env.doc(Decimal("1"))
    await env.submit(doc_id)
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        repo = ApprovalDocRepository(s)
        row = await repo.get(doc_id)
        assert row is not None
        await repo.soft_delete(doc_id, expected_version=row.version)
        await s.commit()
        row.deleted_at = None
        await s.commit()
    assert await env.doc_status(doc_id) == "approved"


@pytest.mark.parametrize(
    "statement",
    [
        update(ApprovalDoc).values(total_amount=Decimal("9")),
        update(ApprovalDoc).values(approval_status="approved"),
        delete(ApprovalDoc),
        insert(ApprovalDoc).values(title="x", approval_status="approved"),
    ],
)
async def test_bulk_writes_to_documents_are_refused(env: Setup, statement: Any) -> None:
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        with engine_transition(), pytest.raises(UnguardedDocumentWrite):
            await s.execute(statement)


async def test_keeping_an_approval_covers_one_saved_document(env: Setup) -> None:
    ids = [await env.doc(Decimal("1")) for _ in range(2)]
    for doc_id in ids:
        await env.submit(doc_id)
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        posted, other = [await s.get_one(ApprovalDoc, doc_id) for doc_id in ids]
        posted.title = "isian pengguna"  # tidak boleh ikut tersimpan di dalam blok
        with pytest.raises(UnguardedDocumentWrite), keep_approval(posted):
            pass
        await s.rollback()
        posted, other = [await s.get_one(ApprovalDoc, doc_id) for doc_id in ids]
        with keep_approval(posted):
            other.title = "x"
            with pytest.raises(UnguardedDocumentWrite):
                await s.flush()
        await s.rollback()
        posted = await s.get_one(ApprovalDoc, ids[0])
        with keep_approval(posted):
            posted.number = f"{posted.number}-T"
            await s.flush()
            assert posted.approval_status == "approved"
            with reopen_on_change():  # isian pengguna menggugurkan, di mana pun dipanggil
                posted.title = "isian pengguna"
                await s.flush()
            assert posted.approval_status == "draft"
        await s.rollback()


@pytest.mark.parametrize("submitted", [True, False])
async def test_the_engine_only_decides_on_saved_content(env: Setup, submitted: bool) -> None:
    doc_id = await env.doc(Decimal("1"))
    if submitted:
        await env.flow()
        await env.submit(doc_id)
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        row = await s.get_one(ApprovalDoc, doc_id)
        if submitted:
            s.expire(row, ["approval_status"])  # status asli tak diketahui -> tolak
        with engine_transition():
            row.approval_status = "approved"
            row.total_amount = Decimal("999")
            with pytest.raises(RecordApprovalPending if submitted else UnguardedDocumentWrite):
                await s.flush()
        await s.rollback()


async def test_reopening_leaves_one_history_line(env: Setup, admin_engine: AsyncEngine) -> None:
    doc_id = await env.doc(Decimal("1"))
    await env.submit(doc_id)
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        row = await s.get_one(ApprovalDoc, doc_id)
        with reopen_on_change():
            await ApprovalDocRepository(s).update(
                doc_id, {"title": "baru"}, expected_version=row.version
            )
        await s.commit()
    async with admin_engine.connect() as conn:
        found = await conn.execute(
            text(
                "SELECT changes FROM audit_log WHERE entity_id = :i AND action = 'update' "
                "AND changes ? 'title'"
            ),
            {"i": doc_id},
        )
        (line,) = found.scalars()
    assert line["approval_status"] == {"old": "approved", "new": "draft"}


async def test_fail_closed_when_flow_exists_but_no_route(
    env: Setup, admin_engine: AsyncEngine
) -> None:
    # Flow yang tak pernah terbit (hanya draf) = tak ada alur -> disetujui otomatis.
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        flow = await svc.create_flow(DOC, "PO")
        await svc.create_draft_version(flow.id)
        await s.commit()
    auto = await env.submit(await env.doc(Decimal("1")))
    assert auto.request is None and auto.document_status == "approved"
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM approval_flow_versions WHERE tenant_id = :t"), {"t": env.tenant_id}
        )
        await conn.execute(
            text("DELETE FROM approval_flows WHERE tenant_id = :t"), {"t": env.tenant_id}
        )
    flow_id = await env.flow()
    # Publish tanpa route default ditolak.
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        version = await svc.create_draft_version(flow_id)
        for r in await svc.routes.for_version(version.id):
            r.condition = {"field": "amount", "op": "gt", "value": "1"}
        await s.flush()
        with pytest.raises(err.FlowInvalid):
            await svc.publish(version.id)
        await s.rollback()
    # Alur dinonaktifkan setelah pernah terbit -> submit ditolak, bukan auto-approve.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE approval_flows SET is_active = false WHERE tenant_id = :t"),
            {"t": env.tenant_id},
        )
    doc_id = await env.doc(Decimal("1"))
    with pytest.raises(err.NoRoute) as info:
        await env.submit(doc_id)
    assert info.value.status_code == 422 and info.value.code == "approval.no_route"
    assert await env.doc_status(doc_id) == "draft"
    # Alur aktif + terbit tetapi route default hilang (data rusak) -> fail-closed.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE approval_flows SET is_active = true WHERE tenant_id = :t"),
            {"t": env.tenant_id},
        )
        await conn.execute(
            text(
                "UPDATE approval_flow_routes SET condition = CAST(:c AS jsonb) WHERE tenant_id = :t"
            ),
            {"t": env.tenant_id, "c": '{"field":"amount","op":"gt","value":"1000000000"}'},
        )
    with pytest.raises(err.NoRoute):
        await env.submit(doc_id)


async def restrict(env: Setup, member_id: UUID, scopes: list[iam.ScopeSpec]) -> None:
    async with adm(env.admin, env.tenant_id) as s:
        member = await s.get(iam.Membership, member_id)
        assert member is not None
        member.scope_all = False
        await iam.set_scopes(s, actor_id=None, membership_id=member_id, scopes=scopes)
        await s.commit()


async def test_approver_scope_must_cover_document_branch(env: Setup) -> None:
    w = env.world
    await env.flow(small_levels=["user"])
    await restrict(env, env.director_member, [iam.ScopeSpec(w.company_x, w.branch_b)])
    sub = await env.submit(await env.doc(Decimal("1"), branch_id=w.branch_a))
    assert sub.request is not None
    await env.dispatch(sub, env.submitter)
    assert await self_notified(env, "approval.requested") == set()  # direktur tak melihat cabang A
    with pytest.raises(err.NotApprover):
        await env.decide(env.director, sub.request.id)
    # Scope cabang yang sama -> sah; company penuh -> sah.
    await restrict(env, env.director_member, [iam.ScopeSpec(w.company_x, w.branch_a)])
    done = await env.decide(env.director, sub.request.id)
    assert done.document_status == "approved"
    sub2 = await env.submit(await env.doc(Decimal("1"), branch_id=w.branch_b))
    assert sub2.request is not None
    with pytest.raises(err.NotApprover):
        await env.decide(env.director, sub2.request.id)
    await restrict(env, env.director_member, [iam.ScopeSpec(w.company_x)])
    assert (await env.decide(env.director, sub2.request.id)).document_status == "approved"


async def test_requested_notification_only_to_approvers_who_see_document(env: Setup) -> None:
    w = env.world
    await env.flow()
    await restrict(env, env.mgr2_member, [iam.ScopeSpec(w.company_x, w.branch_b)])
    sub = await env.submit(await env.doc(Decimal("1"), branch_id=w.branch_a))
    await env.dispatch(sub, env.submitter)
    assert await self_notified(env, "approval.requested") == {env.mgr1}


async def test_history_requires_document_visibility(env: Setup) -> None:
    w = env.world
    await env.flow()
    doc_id = await env.doc(Decimal("1"), branch_id=w.branch_a)
    await env.submit(doc_id)
    async with act(env.factory, env.tenant_id, env.mgr1) as s:
        assert [a.action for a in await ApprovalService(s).history(DOC, doc_id, [DOC_VIEW])] == [
            "submit"
        ]
        with pytest.raises(RecordNotFound):
            await ApprovalService(s).history(DOC, uuid4(), [DOC_VIEW])
    async with factory_scope(env, DataScope.from_rows([(w.company_y, None, None)])) as s:
        with pytest.raises(RecordNotFound):
            await ApprovalService(s).history(DOC, doc_id, [DOC_VIEW])
    async with factory_scope(env, DataScope.from_rows([(w.company_x, w.branch_b, None)])) as s:
        with pytest.raises(RecordNotFound):
            await ApprovalService(s).history(DOC, doc_id, [DOC_VIEW])
    async with factory_scope(env, DataScope.from_rows([(w.company_x, None, None)])) as s:
        assert len(await ApprovalService(s).history(DOC, doc_id, [DOC_VIEW])) == 1


@asynccontextmanager
async def factory_scope(env: Setup, scope: DataScope) -> AsyncIterator[AsyncSession]:
    async with env.factory() as session:
        with tenant_context(env.tenant_id, user_id=env.mgr1, scope=scope):
            yield session


async def test_concurrent_publish_yields_conflict(env: Setup) -> None:
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        flow = await svc.create_flow(DOC, "PO")
        version = await svc.create_draft_version(flow.id)
        route = await svc.add_route(version.id, name="d", priority=1)
        await svc.add_level(
            route.id, level_no=1, name="L1", approver_type="role", role_id=env.role_id
        )
        await s.commit()
        version_id = version.id

    async def attempt() -> object:
        try:
            async with act(env.factory, env.tenant_id, env.submitter) as s:
                out = await ApprovalService(s).publish(version_id)
                await s.commit()
                return out
        except err.ApprovalError as exc:
            return exc
        except RecordConflict as exc:
            return exc

    results = await asyncio.gather(attempt(), attempt())
    errors = [r for r in results if isinstance(r, Exception)]
    assert len(errors) == 1 and getattr(errors[0], "status_code", None) == 409
    assert (
        await env.scalar(
            "SELECT count(*) FROM approval_flow_versions "
            "WHERE tenant_id = :t AND status = 'published'"
        )
        == 1
    )


async def test_comment_on_finished_request_rejected(env: Setup) -> None:
    await env.flow()
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    await env.decide(env.mgr1, sub.request.id)
    async with act(env.factory, env.tenant_id, env.mgr1) as s:
        with pytest.raises(err.NotPending) as info:
            await ApprovalService(s).comment(sub.request.id, "terlambat")
        assert info.value.status_code == 409


async def test_publish_rejects_inactive_or_deleted_approvers(env: Setup) -> None:
    async def try_publish() -> None:
        async with act(env.factory, env.tenant_id, env.submitter) as s:
            svc = ApprovalService(s)
            flow = await svc.create_flow(
                DOC, f"PO-{uuid4().hex[:4]}", company_id=env.world.company_y
            )
            version = await svc.create_draft_version(flow.id)
            route = await svc.add_route(version.id, name="d", priority=1)
            await env._levels(svc, route.id, kinds)
            try:
                await svc.publish(version.id)
            finally:
                await s.rollback()

    kinds = ["user"]
    await try_publish()  # aktif -> lolos
    async with adm(env.admin, env.tenant_id) as s:
        await iam.set_member_status(
            s, actor_id=None, membership_id=env.director_member, status="inactive"
        )
        await s.commit()
    with pytest.raises(err.FlowInvalid):
        await try_publish()
    kinds = ["role"]
    await try_publish()
    async with env.admin.begin() as conn:
        await conn.execute(
            text("UPDATE iam_roles SET deleted_at = now() WHERE id = :r"), {"r": env.role_id}
        )
    with pytest.raises(err.FlowInvalid):
        await try_publish()


async def test_request_route_must_belong_to_request_version(
    env: Setup, admin_engine: AsyncEngine
) -> None:
    flow_id = await env.flow()
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        draft = await svc.create_draft_version(flow_id)  # salinan route versi 2
        other_route = (await svc.routes.for_version(draft.id))[0].id
        await s.commit()
    with pytest.raises(DBAPIError):
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE approval_requests SET route_id = :r WHERE id = :i"),
                {"r": other_route, "i": sub.request.id},
            )


async def test_runtime_role_can_only_update_decision_columns(env: Setup) -> None:
    await env.flow()
    sub = await env.submit(await env.doc(Decimal("1")))
    assert sub.request is not None
    for column, value in (
        ("route_snapshot", "'[]'::jsonb"),
        ("submitted_by", ":u"),
        ("document_id", ":u"),
        ("flow_version_id", ":u"),
    ):
        async with act(env.factory, env.tenant_id, env.submitter) as s:
            await s.connection()
            with pytest.raises(DBAPIError):
                await s.execute(
                    text(f"UPDATE approval_requests SET {column} = {value}"),  # noqa: S608
                    {"u": uuid4()} if ":u" in value else {},
                )
            await s.rollback()
