"""Endpoint `/api/v1/approval/*` (CORE-APV, ADR 0018 addendum B1). Controller tipis.

Permission: konfigurasi alur `core.approval.configure` (baca flow `core.approval.view`); inbox,
detail, riwayat, comment, cancel = `view`; approve/reject/return = `approve` (keabsahan per
dokumen tetap dari resolver approver + empat mata di service). `submit` TIDAK diekspos: diajukan
oleh modul dokumen pemilik lewat `approval.submission`. Setiap aksi: service -> commit ->
`dispatch(outcome)` (notifikasi pasca-commit, ADR 0017) -> commit. Gagal kirim notifikasi tidak
membatalkan keputusan yang sudah commit (dicatat di log).
"""

from collections.abc import Collection, Sequence
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.framework.http_version import IfMatch, set_etag
from app.framework.resource_registry import approval_keys
from app.modules.approval.models import (
    ApprovalAction,
    ApprovalFlowLevel,
    ApprovalFlowRoute,
    ApprovalRequest,
)
from app.modules.approval.permissions import APPROVAL_APPROVE, APPROVAL_CONFIGURE, APPROVAL_VIEW
from app.modules.approval.schemas import (
    NO_NUL,
    ActionRead,
    ActionResult,
    ApproveBody,
    CancelBody,
    CommentBody,
    DecisionBody,
    DocumentTypeList,
    FlowCreate,
    FlowDetail,
    FlowPage,
    FlowRead,
    HistoryRead,
    InboxItem,
    InboxPage,
    LevelCreate,
    LevelRead,
    LevelUpdate,
    LevelView,
    PendingItem,
    PendingPage,
    RequestDetail,
    RequestRead,
    RouteCreate,
    RouteRead,
    RouteUpdate,
    VersionRead,
)
from app.modules.approval.service import ApprovalOutcome, ApprovalService, FlowTree
from app.modules.approval.submission import Approvals, commit_and_notify
from app.modules.iam.access import AccessContext, match_active_company, require_permission
from app.modules.iam.services import member_display_names

router = APIRouter(prefix="/approval", tags=["approval"])

Session = Annotated[AsyncSession, Depends(get_session)]
PageNo = Annotated[int, Query(ge=1, le=10_000)]
PageSize = Annotated[int, Query(ge=1, le=200)]
View = Annotated[AccessContext, Depends(require_permission(APPROVAL_VIEW))]
Approve = Annotated[AccessContext, Depends(require_permission(APPROVAL_APPROVE))]
Configure = Annotated[AccessContext, Depends(require_permission(APPROVAL_CONFIGURE))]
IdempotencyKey = Annotated[UUID | None, Header(alias="Idempotency-Key")]


Service = Approvals


def _request_read(row: ApprovalRequest) -> RequestRead:
    return RequestRead(
        id=row.id,
        document_type=row.document_type,
        document_id=row.document_id,
        company_id=row.company_id,
        status=row.status,
        current_level=row.current_level,
        level_count=row.level_count,
        submitted_by=row.submitted_by,
        submitted_at=row.submitted_at,
        decided_at=row.decided_at,
        # Field kustom bisa dibatasi per role; pembaca melihatnya di dokumennya sendiri.
        context_snapshot={k: v for k, v in row.context_snapshot.items() if k[:7] != "custom."},
        levels=[
            LevelView(level_no=lv["level_no"], name=lv["name"], approver_type=lv["approver_type"])
            for lv in row.route_snapshot
        ],
    )


async def _actions(session: AsyncSession, rows: list[ApprovalAction]) -> list[ActionRead]:
    names = await member_display_names(session, [a.actor_user_id for a in rows])
    out = [ActionRead.model_validate(a) for a in rows]
    for item in out:
        item.actor_name = names.get(item.actor_user_id) or None
    return out


def _level_read(level: ApprovalFlowLevel, show_approvers: bool) -> LevelRead:
    """Id membership/role approver hanya untuk pemegang `configure` (selain itu null)."""
    out = LevelRead.model_validate(level)
    if not show_approvers:
        out.approver_membership_id = None
        out.approver_role_id = None
    return out


def _route_read(
    route: ApprovalFlowRoute,
    levels: Sequence[ApprovalFlowLevel],
    *,
    show_approvers: bool = True,
    hide_condition: bool = False,
) -> RouteRead:
    return RouteRead(
        id=route.id,
        version=route.version,
        name=route.name,
        priority=route.priority,
        condition=None if hide_condition else route.condition,
        condition_hidden=hide_condition,
        levels=[_level_read(lv, show_approvers) for lv in levels],
    )


def _flow_detail(
    tree: FlowTree, *, show_approvers: bool, hidden: Collection[UUID] = ()
) -> FlowDetail:
    base = FlowRead.model_validate(tree.flow)
    versions = [
        VersionRead(
            id=v.version.id,
            flow_id=v.version.flow_id,
            version_no=v.version.version_no,
            status=v.version.status,
            published_at=v.version.published_at,
            routes=[
                _route_read(
                    r.route,
                    r.levels,
                    show_approvers=show_approvers,
                    hide_condition=r.route.id in hidden,
                )
                for r in v.routes
            ],
        )
        for v in tree.versions
    ]
    return FlowDetail(**base.model_dump(), versions=versions)


async def _finish(service: ApprovalService, outcome: ApprovalOutcome) -> ActionResult:
    """Commit aksi, lalu kirim notifikasi pasca-commit (kegagalan notifikasi tidak membatalkan)."""
    request = outcome.request
    result = ActionResult(
        request_id=request.id if request else None,
        request_status=request.status if request else None,
        current_level=request.current_level if request else None,
        document_status=outcome.document_status,
        replayed=outcome.replayed,
    )
    await commit_and_notify(service, outcome)
    return result


# ------------------------------------------------------------------ konfigurasi alur
@router.get("/document-types", response_model=DocumentTypeList)
async def list_document_types(access: View) -> DocumentTypeList:
    """Bantuan mengisi `document_type` alur: hanya data yang boleh dilihat pemanggil."""
    return DocumentTypeList(items=[k for k in approval_keys() if f"{k}.view" in access.permissions])


@router.get("/flows", response_model=FlowPage)
async def list_flows(
    _: View, service: Service, page: PageNo = 1, page_size: PageSize = 50
) -> FlowPage:
    result = await service.flows.list(page=page, page_size=page_size)
    return FlowPage(
        items=[FlowRead.model_validate(f) for f in result.items],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
    )


@router.post("/flows", response_model=FlowRead, status_code=201)
async def create_flow(body: FlowCreate, access: Configure, service: Service) -> FlowRead:
    if body.company_id is not None:
        match_active_company(access, body.company_id)
    flow = await service.create_flow(body.document_type, body.name, company_id=body.company_id)
    out = FlowRead.model_validate(flow)
    await service.session.commit()
    return out


@router.get("/flows/{flow_id}", response_model=FlowDetail)
async def get_flow(flow_id: UUID, access: View, service: Service) -> FlowDetail:
    """Flow dalam scope user. Id approver, dan syarat pada field kustom yang tertutup bagi pembaca,
    hanya terlihat bila punya `configure`."""
    tree = await service.flow_tree(flow_id)
    manager = APPROVAL_CONFIGURE in access.permissions
    hidden = frozenset[UUID]() if manager else await service.hidden_conditions(tree, access)
    return _flow_detail(tree, show_approvers=manager, hidden=hidden)


@router.post("/flows/{flow_id}/versions", response_model=VersionRead, status_code=201)
async def create_draft_version(flow_id: UUID, _: Configure, service: Service) -> VersionRead:
    """Draf baru (disalin dari versi terbit); bila draf sudah ada, draf itu dikembalikan."""
    draft = await service.create_draft_version(flow_id)
    await service.session.commit()
    tree = await service.flow_tree(flow_id)
    version = next(v for v in _flow_detail(tree, show_approvers=True).versions if v.id == draft.id)
    return version


@router.post("/versions/{version_id}/routes", response_model=RouteRead, status_code=201)
async def add_route(
    version_id: UUID, body: RouteCreate, access: Configure, service: Service
) -> RouteRead:
    route = await service.add_route(
        version_id,
        name=body.name,
        priority=body.priority,
        condition=body.condition,
        audience=access,
    )
    out = _route_read(route, [])
    await service.session.commit()
    return out


@router.patch("/routes/{route_id}", response_model=RouteRead)
async def update_route(
    route_id: UUID,
    body: RouteUpdate,
    version: IfMatch,
    access: Configure,
    service: Service,
    response: Response,
) -> RouteRead:
    """Hanya pada versi draf."""
    route = await service.update_route(
        route_id, body.model_dump(exclude_unset=True), expected_version=version, audience=access
    )
    out = _route_read(route, await service.levels.for_route(route_id))
    await service.session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/routes/{route_id}", status_code=204)
async def delete_route(route_id: UUID, version: IfMatch, _: Configure, service: Service) -> None:
    """Hapus route draf beserta jenjangnya."""
    await service.delete_route(route_id, expected_version=version)
    await service.session.commit()


@router.post("/routes/{route_id}/levels", response_model=LevelRead, status_code=201)
async def add_level(route_id: UUID, body: LevelCreate, _: Configure, service: Service) -> LevelRead:
    level = await service.add_level(
        route_id,
        level_no=body.level_no,
        name=body.name,
        approver_type=body.approver_type,
        membership_id=body.membership_id,
        role_id=body.role_id,
        ref=body.ref,
    )
    out = LevelRead.model_validate(level)
    await service.session.commit()
    return out


@router.patch("/levels/{level_id}", response_model=LevelRead)
async def update_level(
    level_id: UUID,
    body: LevelUpdate,
    version: IfMatch,
    _: Configure,
    service: Service,
    response: Response,
) -> LevelRead:
    """Hanya pada versi draf. `level_no` yang sudah dipakai menukar kedua jenjang."""
    level = await service.update_level(
        level_id, body.model_dump(exclude_unset=True), expected_version=version
    )
    out = LevelRead.model_validate(level)
    await service.session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/levels/{level_id}", status_code=204)
async def delete_level(level_id: UUID, version: IfMatch, _: Configure, service: Service) -> None:
    """Hapus jenjang draf; jenjang sesudahnya maju satu nomor."""
    await service.delete_level(level_id, expected_version=version)
    await service.session.commit()


@router.post("/versions/{version_id}/publish", response_model=VersionRead)
async def publish_version(version_id: UUID, access: Configure, service: Service) -> VersionRead:
    version = await service.publish(version_id, audience=access)
    flow_id = version.flow_id
    await service.session.commit()
    tree = await service.flow_tree(flow_id)
    return next(v for v in _flow_detail(tree, show_approvers=True).versions if v.id == version_id)


# ------------------------------------------------------------------ inbox & detail
@router.get("/inbox", response_model=InboxPage)
async def inbox(
    access: View,
    service: Service,
    page: PageNo = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    document_type: Annotated[
        str | None, Query(min_length=1, max_length=100, pattern=NO_NUL)
    ] = None,
) -> InboxPage:
    """Request menunggu aksi user ini pada jenjang berjalan (aturan sama dengan approve).

    `document_type` (opsional) menyaring jenis dokumen di SQL sebelum paging. `truncated` = hanya
    pengajuan terlama yang diperiksa; saring per company atau jenis untuk memeriksa sisanya.
    """
    rows, has_more, truncated = await service.inbox(
        page=page, page_size=page_size, document_type=document_type
    )
    names = await member_display_names(service.session, [r.submitted_by for r, _, _ in rows])
    return InboxPage(
        items=[
            InboxItem(
                **_request_read(r).model_dump(),
                document_label=label,
                link=link,
                submitted_by_name=names.get(r.submitted_by) or None,
            )
            for r, label, link in rows
        ],
        page=page,
        page_size=page_size,
        has_more=has_more,
        truncated=truncated,
        can_manage=APPROVAL_CONFIGURE in access.permissions,
    )


@router.get("/requests", response_model=PendingPage)
async def list_pending(
    _: Configure,
    service: Service,
    page: PageNo = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    document_type: Annotated[
        str | None, Query(min_length=1, max_length=100, pattern=NO_NUL)
    ] = None,
) -> PendingPage:
    """Semua request menunggu yang dokumennya dalam scope pemanggil, terlama dulu (#16).

    Untuk pengelola alur: menemukan pengajuan macet (`has_approver=false`) lalu membatalkannya.
    """
    rows, has_more = await service.pending(
        page=page, page_size=page_size, document_type=document_type
    )
    names = await member_display_names(service.session, [r.request.submitted_by for r in rows])
    return PendingPage(
        items=[
            PendingItem(
                **_request_read(r.request).model_dump(),
                document_label=r.label,
                link=r.link,
                submitted_by_name=names.get(r.request.submitted_by) or None,
                has_approver=r.has_approver,
            )
            for r in rows
        ],
        page=page,
        page_size=page_size,
        has_more=has_more,
    )


@router.get("/requests/{request_id}", response_model=RequestDetail)
async def get_request(request_id: UUID, access: View, service: Service) -> RequestDetail:
    """Detail + log aksi. Syarat: `core.approval.view`, dokumen induk dalam scope, dan izin lihat
    jenis datanya. Selama menunggu, pengaju, penyetuju, dan pengelola alur tidak butuh izin itu."""
    view = await service.get_request(request_id, access.permissions)
    request, actions = view.request, view.actions
    can = await service.abilities(request, actions, manage=APPROVAL_CONFIGURE in access.permissions)
    names = await member_display_names(service.session, [request.submitted_by])
    return RequestDetail(
        **_request_read(request).model_dump(),
        document_label=view.label,
        link=view.link,
        files_deleted=view.files_deleted,
        actions=await _actions(service.session, actions),
        submitted_by_name=names.get(request.submitted_by) or None,
        can_decide=can.can_decide and APPROVAL_APPROVE in access.permissions,
        can_comment=can.can_comment,
        cancel_as=can.cancel_as,
    )


# ------------------------------------------------------------------ aksi
@router.post("/requests/{request_id}/approve", response_model=ActionResult)
async def approve(
    request_id: UUID, body: ApproveBody, _: Approve, service: Service, key: IdempotencyKey = None
) -> ActionResult:
    outcome = await service.approve(
        request_id, expected_level=body.expected_level, comment=body.comment, idempotency_key=key
    )
    return await _finish(service, outcome)


@router.post("/requests/{request_id}/reject", response_model=ActionResult)
async def reject(
    request_id: UUID, body: DecisionBody, _: Approve, service: Service, key: IdempotencyKey = None
) -> ActionResult:
    outcome = await service.reject(
        request_id, expected_level=body.expected_level, reason=body.reason, idempotency_key=key
    )
    return await _finish(service, outcome)


@router.post("/requests/{request_id}/return", response_model=ActionResult)
async def return_for_revision(
    request_id: UUID, body: DecisionBody, _: Approve, service: Service, key: IdempotencyKey = None
) -> ActionResult:
    outcome = await service.return_for_revision(
        request_id, expected_level=body.expected_level, reason=body.reason, idempotency_key=key
    )
    return await _finish(service, outcome)


@router.post("/requests/{request_id}/comment", response_model=ActionResult)
async def comment(request_id: UUID, body: CommentBody, _: View, service: Service) -> ActionResult:
    return await _finish(service, await service.comment(request_id, body.text))


@router.post("/requests/{request_id}/cancel", response_model=ActionResult)
async def cancel(
    request_id: UUID, access: View, service: Service, body: CancelBody | None = None
) -> ActionResult:
    """Pengaju, atau pengelola alur dengan alasan (dicek service); dokumen kembali `draft`."""
    outcome = await service.cancel(
        request_id,
        reason=body.reason if body else None,
        manage=APPROVAL_CONFIGURE in access.permissions,
    )
    return await _finish(service, outcome)


# ------------------------------------------------------------------ riwayat
@router.get("/history", response_model=HistoryRead)
async def history(
    access: View, service: Service, document_type: str, document_id: UUID
) -> HistoryRead:
    """Riwayat aksi per dokumen.

    Syarat (fail-closed): `core.approval.view`, izin lihat jenis datanya dengan modul yang aktif
    (selain itu 403, sebelum dokumennya dimuat), dan dokumen induk ter-resolve lewat repository
    ber-scope (tenant, company aktif `X-Company-Id`, DataScope user). Dokumen di luar itu = 404
    seragam (sama dengan tidak ada/tenant lain). Jenis dokumen tak terdaftar = 422.
    """
    rows = await service.history(document_type, document_id, access.permissions)
    return HistoryRead(
        document_type=document_type,
        document_id=document_id,
        actions=await _actions(service.session, rows),
    )
