"""`ApprovalService`: konfigurasi alur + engine persetujuan (ADR 0018 §2-§6).

Service TIDAK commit (transaksi milik pemanggil). Notifikasi baru boleh dikirim setelah commit:
aksi mengembalikan `ApprovalOutcome`; pemanggil memanggil `await service.dispatch(outcome)`
sesudah commit (ADR 0017). Urutan kunci baris tetap: dokumen -> request.
"""

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app.core.tenancy.context import current_user_id, get_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.approval import (
    EDITORS_COLUMN,
    SUBMITTABLE,
    ApprovalSpec,
    content_editors,
    engine_transition,
    model_for,
    spec_of,
)
from app.framework.attachments.service import count_deleted_files
from app.framework.audit.recorder import record_event
from app.framework.custom_fields.service import CustomFieldService
from app.framework.custom_fields.visibility import FieldAudience
from app.framework.errors import (
    CompanyAccessDenied,
    PermissionDenied,
    RecordConflict,
    RecordNotFound,
)
from app.framework.plan_quota import prepare_quota_lock
from app.framework.record import BaseRecord
from app.framework.repository import TenantRepository
from app.framework.ui_meta import ModelUI, permission_code
from app.modules.approval import events as ev
from app.modules.approval import resolvers
from app.modules.approval.conditions import (
    CUSTOM_PREFIX,
    condition_fields,
    evaluate,
    validate_condition,
)
from app.modules.approval.errors import (
    ApproverTypeUnavailable,
    CommentInvalid,
    ConditionInvalid,
    ConditionRestricted,
    DocumentTypeUnknown,
    FlowExists,
    FlowInvalid,
    IdempotencyMismatch,
    NoRoute,
    NotApprover,
    NotPending,
    NotSubmittable,
    PositionTaken,
    ReasonRequired,
    SelfApproval,
    StaleLevel,
    VersionImmutable,
)
from app.modules.approval.models import (
    MAX_COMMENT,
    ApprovalAction,
    ApprovalFlow,
    ApprovalFlowLevel,
    ApprovalFlowRoute,
    ApprovalFlowVersion,
    ApprovalRequest,
)
from app.modules.approval.permissions import APPROVAL_CONFIGURE
from app.modules.approval.repositories import (
    ActionRepository,
    FlowRepository,
    LevelRepository,
    RequestRepository,
    RouteRepository,
    VersionRepository,
)
from app.modules.enablement.service import module_enabled
from app.modules.iam.services import (
    active_user_of_membership,
    lock_active_roles,
    member_display_names,
)
from app.modules.notifications.service import NotificationService

MIN_REASON = 3
INBOX_SCAN_LIMIT = 1000  # request yang diperiksa per permintaan inbox
INBOX_BATCH = 200

type _Pending = tuple[ApprovalRequest, Any, ApprovalSpec, list[ApprovalAction]]
type _InboxRow = tuple[ApprovalRequest, str | None, str | None]  # request, label, tautan
type _KnownApprovers = dict[tuple[str, resolvers.DocScope], set[UUID]]


@dataclass(frozen=True, slots=True)
class PendingNotification:
    event_type: str
    recipients: tuple[UUID, ...]
    payload: dict[str, Any]
    link: str | None = None


@dataclass(slots=True)
class ApprovalOutcome:
    """Hasil aksi. `request` = None bila dokumen disetujui otomatis (tanpa alur yang cocok)."""

    request: ApprovalRequest | None
    document_status: str
    notifications: list[PendingNotification] = field(default_factory=list)
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class PendingRequest:
    """Request `pending` dalam jangkauan pengelola alur. Tanpa approver sah = macet."""

    request: ApprovalRequest
    label: str | None
    link: str | None
    has_approver: bool


@dataclass(frozen=True, slots=True)
class RequestView:
    """Satu request beserta log aksinya, serta nama dan tautan dokumennya."""

    request: ApprovalRequest
    actions: list[ApprovalAction]
    label: str | None
    link: str | None
    files_deleted: int  # sejak persetujuan terakhir, atau sejak pengajuan pertama


@dataclass(frozen=True, slots=True)
class RequestAbilities:
    """Aksi yang boleh dilakukan aktor atas satu request (petunjuk UI; aksi mengecek ulang)."""

    can_decide: bool = False
    can_comment: bool = False
    cancel_as: Literal["submitter", "manager"] | None = None


def _custom_keys(condition: Mapping[str, Any] | None) -> frozenset[str]:
    """Key field kustom yang dipakai syarat ini."""
    names = condition_fields(condition) if condition is not None else ()
    return frozenset(n.removeprefix(CUSTOM_PREFIX) for n in names if n.startswith(CUSTOM_PREFIX))


@dataclass(frozen=True, slots=True)
class RouteTree:
    route: ApprovalFlowRoute
    levels: list[ApprovalFlowLevel]


@dataclass(frozen=True, slots=True)
class VersionTree:
    version: ApprovalFlowVersion
    routes: list[RouteTree]


@dataclass(frozen=True, slots=True)
class FlowTree:
    flow: ApprovalFlow
    versions: list[VersionTree]


class _DocumentRepository(TenantRepository[Any]):
    """Akses dokumen ber-`__approval__` apa pun lewat registry (query ter-scope tenant/scope)."""

    def __init__(self, session: AsyncSession, model: type[BaseRecord]) -> None:
        super().__init__(session)
        self.model = model

    async def locked(self, document_id: UUID) -> Any | None:
        """Sama dengan `ResourceRepository.locked`: tunggu paling lama 3 detik, lalu 409."""
        await ensure_tenant_bound(self.session)
        await prepare_quota_lock(self.session, "document lock")
        stmt = (
            self.select()
            .where(self.model.id == document_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(stmt)).one_or_none()


def _jsonable(value: object) -> object:
    if isinstance(value, Decimal | UUID):
        return str(value)
    if isinstance(value, list | tuple | set | frozenset):
        return [_jsonable(v) for v in value]
    return value


def _actor() -> UUID:
    user_id = current_user_id()
    if user_id is None:
        raise PermissionDenied()
    return user_id


def _clean_text(value: str | None, *, minimum: int) -> str | None:
    text = (value or "").strip()
    if len(text) > MAX_COMMENT:
        raise CommentInvalid()
    return text if len(text) >= minimum and text else None


class ApprovalService:
    def __init__(self, session: AsyncSession, notifier: NotificationService | None = None) -> None:
        self.session = session
        self._notifier = notifier
        self.flows = FlowRepository(session)
        self.versions = VersionRepository(session)
        self.routes = RouteRepository(session)
        self.levels = LevelRepository(session)
        self.requests = RequestRepository(session)
        self.actions = ActionRepository(session)

    # =============================================================== konfigurasi alur
    @staticmethod
    async def _create[T: BaseRecord](repo: TenantRepository[T], values: Mapping[str, Any]) -> T:
        try:
            return await repo.create(values)
        except IntegrityError as exc:  # unik (urutan/prioritas/versi ganda) -> 409
            raise RecordConflict() from exc

    async def create_flow(
        self, document_type: str, name: str, *, company_id: UUID | None = None
    ) -> ApprovalFlow:
        if model_for(document_type) is None:
            raise DocumentTypeUnknown()
        self._check_write_scope(company_id)
        for existing in await self.flows.candidates(document_type, company_id):
            if existing.company_id == company_id:
                raise FlowExists()
        # Flow nonaktif tetap menempati slot unik; cek lewat DB bila ada.
        try:
            return await self.flows.create(
                {
                    "document_type": document_type,
                    "name": name,
                    "company_id": company_id,
                    "is_active": True,
                }
            )
        except IntegrityError as exc:
            raise FlowExists() from exc

    async def create_draft_version(self, flow_id: UUID) -> ApprovalFlowVersion:
        """Draf baru (satu draf per flow), disalin dari versi terbit terakhir bila ada."""
        flow = await self.flows.get(flow_id)
        if flow is None:
            raise RecordNotFound()
        self._check_write_scope(flow.company_id)
        versions = await self.versions.for_flow(flow_id)
        for v in versions:
            if v.status == "draft":
                return v
        source = next((v for v in reversed(versions) if v.status == "published"), None)
        if source is None and versions:
            source = versions[-1]
        draft = await self._create(
            self.versions,
            {
                "flow_id": flow_id,
                "version_no": max((v.version_no for v in versions), default=0) + 1,
                "status": "draft",
            },
        )
        if source is not None:
            for route in await self.routes.for_version(source.id):
                new_route = await self._create(
                    self.routes,
                    {
                        "version_id": draft.id,
                        "priority": route.priority,
                        "name": route.name,
                        "condition": route.condition,
                    },
                )
                for level in await self.levels.for_route(route.id):
                    await self._create(
                        self.levels,
                        {
                            "route_id": new_route.id,
                            "level_no": level.level_no,
                            "name": level.name,
                            "approver_type": level.approver_type,
                            "approver_membership_id": level.approver_membership_id,
                            "approver_role_id": level.approver_role_id,
                            "approver_ref": level.approver_ref,
                        },
                    )
        return draft

    @staticmethod
    def _check_write_scope(company_id: UUID | None) -> None:
        """Tulis konfigurasi: tenant-wide (company NULL) wajib scope `all`; company wajib dalam
        scope. Tanpa scope = ditolak (fail-closed). Pola `CurrencyService._check_company_scope`."""
        ctx = get_context()
        scope = ctx.scope if ctx is not None else None
        if scope is None or (company_id is None and not scope.all):
            raise CompanyAccessDenied()
        if company_id is not None and not scope.can_access_company(company_id):
            raise CompanyAccessDenied()

    async def _draft(self, version_id: UUID) -> ApprovalFlowVersion:
        """Kunci versi draf. Flow induk wajib terlihat (scope; selain itu 404) dan boleh ditulis."""
        version = await self.versions.locked(version_id)
        if version is None:
            raise RecordNotFound()
        flow = await self.flows.get(version.flow_id)
        if flow is None:
            raise RecordNotFound()
        self._check_write_scope(flow.company_id)
        if version.status != "draft":
            raise VersionImmutable()
        return version

    async def add_route(
        self,
        version_id: UUID,
        *,
        name: str,
        priority: int,
        condition: Mapping[str, Any] | None = None,
        audience: FieldAudience | None = None,
    ) -> ApprovalFlowRoute:
        await self._draft(version_id)
        normalized = await self._check_route(version_id, None, priority, condition)
        await self._ensure_fields_visible(version_id, [normalized], audience)
        return await self._create(
            self.routes,
            {
                "version_id": version_id,
                "name": name,
                "priority": priority,
                "condition": normalized,
            },
        )

    async def _check_route(
        self,
        version_id: UUID,
        route_id: UUID | None,
        priority: int,
        condition: Mapping[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Kondisi ternormalisasi; prioritas unik dan maksimal satu route default per versi."""
        normalized = validate_condition(condition) if condition is not None else None
        others = [r for r in await self.routes.for_version(version_id) if r.id != route_id]
        if any(r.priority == priority for r in others):
            raise PositionTaken()
        if normalized is None and any(r.condition is None for r in others):
            raise FlowInvalid()
        return normalized

    async def _ensure_fields_visible(
        self,
        version_id: UUID,
        conditions: Iterable[Mapping[str, Any] | None],
        audience: FieldAudience | None,
    ) -> None:
        """Jalur yang terpilih membocorkan nilai field di syaratnya. Jadi syarat pada field kustom
        yang dibatasi role hanya boleh dibuat oleh yang boleh melihat field itu (#330). Field yang
        belum ada ditolak: syaratnya bisa ditanam sebelum field itu dibuat dan dibatasi."""
        keys = {key for condition in conditions for key in _custom_keys(condition)}
        if not keys:
            return
        version = await self.versions.get(version_id)
        flow = await self.flows.get(version.flow_id) if version is not None else None
        model = model_for(flow.document_type) if flow is not None else None
        model_key = getattr(model, "__custom_fields_model__", None)
        if model_key is None:
            raise ConditionInvalid()
        unknown, hidden = await CustomFieldService(self.session).screen_keys(
            model_key, keys, audience
        )
        if hidden:
            raise ConditionRestricted()
        if unknown:
            raise ConditionInvalid()

    async def _draft_route(self, route_id: UUID) -> ApprovalFlowRoute:
        """Route pada draf yang sudah dikunci; dibaca ulang karena bisa terhapus saat menunggu."""
        route = await self.routes.get(route_id)
        if route is None:
            raise RecordNotFound()
        await self._draft(route.version_id)
        for current in await self.routes.for_version(route.version_id):
            if current.id == route_id:
                return current
        raise RecordNotFound()

    async def update_route(
        self,
        route_id: UUID,
        changes: Mapping[str, Any],
        *,
        expected_version: int,
        audience: FieldAudience | None = None,
    ) -> ApprovalFlowRoute:
        """Ubah `name`/`priority`/`condition` (None = route default) pada draf."""
        route = await self._draft_route(route_id)
        condition = await self._check_route(
            route.version_id,
            route_id,
            changes.get("priority", route.priority),
            changes.get("condition", route.condition),
        )
        values = dict(changes)
        if "condition" in values:
            values["condition"] = condition
            if condition != route.condition:  # syarat lama buatan orang lain boleh tetap ada
                await self._ensure_fields_visible(route.version_id, [condition], audience)
        return await self.routes.update(route_id, values, expected_version=expected_version)

    async def delete_route(self, route_id: UUID, *, expected_version: int) -> None:
        """Hapus route draf beserta jenjangnya."""
        await self._draft_route(route_id)
        levels = await self.levels.for_route(route_id)
        batch = await self.routes.soft_delete(route_id, expected_version=expected_version)
        for level in levels:
            await self.levels.soft_delete(level.id, expected_version=level.version, batch_id=batch)

    async def add_level(
        self,
        route_id: UUID,
        *,
        level_no: int,
        name: str,
        approver_type: str,
        membership_id: UUID | None = None,
        role_id: UUID | None = None,
        ref: str | None = None,
    ) -> ApprovalFlowLevel:
        await self._draft_route(route_id)
        if any(lv.level_no == level_no for lv in await self.levels.for_route(route_id)):
            raise PositionTaken()
        approver = await self._approver(approver_type, membership_id, role_id, ref)
        return await self._create(
            self.levels, {"route_id": route_id, "level_no": level_no, "name": name, **approver}
        )

    async def _approver(
        self, approver_type: str, membership_id: UUID | None, role_id: UUID | None, ref: str | None
    ) -> dict[str, Any]:
        """Kolom approver tervalidasi: tepat satu sumber sesuai tipenya, role aktif & terkunci."""
        sources = {"user": membership_id, "role": role_id}
        if approver_type in sources:
            if sources[approver_type] is None or ref is not None:
                raise FlowInvalid()
            if (membership_id is not None) + (role_id is not None) != 1:
                raise FlowInvalid()
        elif approver_type in ("position", "supervisor"):
            if not ref or membership_id is not None or role_id is not None:
                raise FlowInvalid()
        else:
            raise FlowInvalid()
        if role_id is not None and not await lock_active_roles(self.session, {role_id}):
            raise FlowInvalid()  # FK tetap lolos untuk role yang sudah dihapus
        return {
            "approver_type": approver_type,
            "approver_membership_id": membership_id,
            "approver_role_id": role_id,
            "approver_ref": ref,
        }

    async def _draft_level(
        self, level_id: UUID
    ) -> tuple[ApprovalFlowLevel, list[ApprovalFlowLevel]]:
        """Jenjang pada draf yang sudah dikunci dan jenjang lain di route yang sama (urut)."""
        level = await self.levels.get(level_id)
        if level is None:
            raise RecordNotFound()
        await self._draft_route(level.route_id)
        levels = await self.levels.for_route(level.route_id)
        for current in levels:
            if current.id == level_id:
                return current, [lv for lv in levels if lv.id != level_id]
        raise RecordNotFound()

    async def update_level(
        self, level_id: UUID, changes: Mapping[str, Any], *, expected_version: int
    ) -> ApprovalFlowLevel:
        """Ubah `name`, `level_no`, atau approver (`approver_type` + satu sumbernya) pada draf.
        Nomor yang sudah dipakai jenjang lain berarti keduanya bertukar tempat."""
        level, others = await self._draft_level(level_id)
        values = {k: changes[k] for k in ("name", "level_no") if k in changes}
        if "approver_type" in changes:
            values |= await self._approver(
                changes["approver_type"],
                changes.get("membership_id"),
                changes.get("role_id"),
                changes.get("ref"),
            )
        before, after = level.level_no, values.get("level_no", level.level_no)
        other = next((lv for lv in others if lv.level_no == after), None)
        if other is not None:
            await self.levels.park(other)
        level = await self.levels.update(level_id, values, expected_version=expected_version)
        if other is not None:
            other.level_no = before
            await self.session.flush()
        return level

    async def delete_level(self, level_id: UUID, *, expected_version: int) -> None:
        """Hapus jenjang draf; jenjang sesudahnya maju satu nomor agar tetap berurutan."""
        level, others = await self._draft_level(level_id)
        await self.levels.soft_delete(level_id, expected_version=expected_version)
        for follower in others:
            if follower.level_no > level.level_no:
                follower.level_no -= 1
                await self.session.flush()  # satu per satu: nomor harus kosong lebih dulu

    async def _ensure_approver_active(self, level: ApprovalFlowLevel) -> None:
        active = True
        if level.approver_type == "user" and level.approver_membership_id is not None:
            active = (
                await active_user_of_membership(self.session, level.approver_membership_id)
                is not None
            )
        elif level.approver_type == "role" and level.approver_role_id is not None:
            active = bool(await lock_active_roles(self.session, {level.approver_role_id}))
        if not active:
            raise FlowInvalid()

    async def publish(
        self, version_id: UUID, *, audience: FieldAudience | None = None
    ) -> ApprovalFlowVersion:
        """Validasi penuh lalu terbitkan; versi terbit sebelumnya menjadi `retired`."""
        actor = _actor()
        version = await self._draft(version_id)
        flow = await self.flows.get(version.flow_id)
        if flow is None:
            raise RecordNotFound()
        routes = await self.routes.for_version(version_id)
        # Fail-closed: tepat satu route default agar dokumen tak pernah "lolos" tanpa jalur.
        if sum(1 for r in routes if r.condition is None) != 1:
            raise FlowInvalid()
        for route in routes:
            if route.condition is not None:
                validate_condition(route.condition)
            levels = await self.levels.for_route(route.id)
            if not levels or [lv.level_no for lv in levels] != list(range(1, len(levels) + 1)):
                raise FlowInvalid()
            if any(not resolvers.is_available(lv.approver_type) for lv in levels):
                raise ApproverTypeUnavailable()
            for lv in levels:  # approver user/role harus aktif & ada saat publish
                await self._ensure_approver_active(lv)
        previous = await self.versions.published(flow.id)
        live = await self.routes.for_version(previous.id) if previous is not None else []
        added = [r.condition for r in routes if r.condition not in [p.condition for p in live]]
        await self._ensure_fields_visible(version_id, added, audience)
        try:
            if previous is not None:
                previous.status = "retired"
                await self.session.flush()  # bebaskan unik parsial "satu terbit per flow"
            version.status = "published"
            version.published_at = datetime.now(UTC)
            version.published_by = actor
            await self.session.flush()
        except (IntegrityError, StaleDataError) as exc:  # publish bersamaan pada flow yang sama
            raise RecordConflict() from exc
        return version

    # =============================================================== engine: submit
    async def submit(self, document_type: str, document_id: UUID) -> ApprovalOutcome:
        actor = _actor()
        model = model_for(document_type)
        spec = spec_of(model)
        if model is None or spec is None:
            raise DocumentTypeUnknown()
        doc = await _DocumentRepository(self.session, model).locked(document_id)
        if doc is None:
            raise RecordNotFound()
        status = getattr(doc, spec.status_column)
        if status == "pending":  # submit ganda: kembalikan instance yang ada
            existing = await self.requests.pending_for(document_type, document_id)
            if existing is not None:
                return ApprovalOutcome(existing, status, replayed=True)
        if status not in SUBMITTABLE:
            raise NotSubmittable()
        company_id: UUID | None = getattr(doc, spec.company_column, None)

        picked = await self._select_route(spec, doc, company_id)
        if picked is None:  # tanpa flow/route cocok -> disetujui otomatis, tercatat audit
            await self._set_status(doc, spec, "approved")
            await record_event(
                self.session,
                "status_change",
                entity_type=type(doc).__tablename__,  # tanpa request: tampil di riwayat record-nya
                entity_id=document_id,
                company_id=company_id,
                changes={"approval": "not_required"},  # `details` tidak ditampilkan ke pengguna
                details={"approval_action": "submit"},
            )
            return ApprovalOutcome(None, "approved")
        version, route, levels, context = picked
        # Alur bisa diganti lalu role lamanya dihapus sementara transaksi ini berjalan: tanpa kunci
        # ini dokumen menunggu role yang sudah tidak ada (#271).
        roles = {lv.approver_role_id for lv in levels if lv.approver_role_id is not None}
        if await lock_active_roles(self.session, roles) != roles:
            raise FlowInvalid()
        request = await self.requests.create(
            {
                "document_type": document_type,
                "document_id": document_id,
                "company_id": company_id,
                "flow_version_id": version.id,
                "route_id": route.id,
                "status": "pending",
                "current_level": 1,
                "level_count": len(levels),
                "submitted_by": actor,
                "submitted_at": datetime.now(UTC),
                "context_snapshot": context,
                "route_snapshot": [self._level_snapshot(lv) for lv in levels],
            }
        )
        await self._set_status(doc, spec, "pending")
        await self._log(request, "submit", actor, level_no=None, comment=None, key=None)
        await self._audit(request, "status_change", "submit", actor, level_no=None, comment=None)
        outcome = ApprovalOutcome(request, "pending")
        await self._notify_requested(outcome, request, spec, doc, actor)
        return outcome

    async def _select_route(
        self, spec: ApprovalSpec, doc: Any, company_id: UUID | None
    ) -> (
        tuple[ApprovalFlowVersion, ApprovalFlowRoute, list[ApprovalFlowLevel], dict[str, Any]]
        | None
    ):
        ever_published = False
        for flow in await self.flows.candidates(spec.document_type, company_id):
            if flow.company_id is not None and flow.company_id != company_id:
                continue
            versions = await self.versions.for_flow(flow.id)
            ever_published = ever_published or any(v.status != "draft" for v in versions)
            version = next((v for v in versions if v.status == "published"), None)
            if not flow.is_active or version is None:
                continue
            routes = await self.routes.for_version(version.id)
            wanted: set[str] = set()
            for r in routes:
                if r.condition is not None:
                    wanted |= condition_fields(r.condition)
            context = self._build_context(spec, doc, wanted)
            chosen = next(
                (r for r in routes if r.condition is not None and evaluate(r.condition, context)),
                None,
            ) or next((r for r in routes if r.condition is None), None)
            if chosen is None:
                raise NoRoute()  # fail-closed: flow terbit tetapi tak ada jalur cocok
            levels = await self.levels.for_route(chosen.id)
            if not levels:
                raise FlowInvalid()
            # Nilai field kustom tidak disalin: pengajuan tidak pernah di-purge, dan nilainya bisa
            # data pribadi (#330). Jalur yang terpilih sudah tercatat di `route_id`.
            snapshot = {
                k: _jsonable(v)
                for k, v in context.items()
                if k in wanted and not k.startswith(CUSTOM_PREFIX)
            }
            return version, chosen, levels, snapshot
        if ever_published:
            raise NoRoute()  # alur pernah terbit tetapi kini nonaktif/tanpa versi terbit
        return None  # tidak pernah ada alur untuk jenis dokumen ini -> disetujui otomatis

    @staticmethod
    def _build_context(spec: ApprovalSpec, doc: Any, wanted: set[str]) -> dict[str, Any]:
        context: dict[str, Any] = {
            name: getattr(doc, attr, None) for name, attr in spec.context.items()
        }
        context.setdefault("company_id", getattr(doc, spec.company_column, None))
        hook = getattr(doc, "approval_context", None)
        if callable(hook):
            context.update(hook())
        custom = getattr(doc, "custom_fields", None) or {}
        for name in wanted:
            if name.startswith(CUSTOM_PREFIX):
                context[name] = custom.get(name.removeprefix(CUSTOM_PREFIX))
        return context

    @staticmethod
    def _level_snapshot(level: ApprovalFlowLevel) -> dict[str, Any]:
        return {
            "level_no": level.level_no,
            "name": level.name,
            "approver_type": level.approver_type,
            "membership_id": str(level.approver_membership_id)
            if level.approver_membership_id
            else None,
            "role_id": str(level.approver_role_id) if level.approver_role_id else None,
            "ref": level.approver_ref,
        }

    # =============================================================== engine: keputusan
    async def approve(
        self,
        request_id: UUID,
        *,
        expected_level: int,
        comment: str | None = None,
        idempotency_key: UUID | None = None,
    ) -> ApprovalOutcome:
        text = _clean_text(comment, minimum=0)
        return await self._decide(request_id, "approve", expected_level, text, idempotency_key)

    async def reject(
        self,
        request_id: UUID,
        *,
        expected_level: int,
        reason: str,
        idempotency_key: UUID | None = None,
    ) -> ApprovalOutcome:
        text = _clean_text(reason, minimum=MIN_REASON)
        if text is None:
            raise ReasonRequired()
        return await self._decide(request_id, "reject", expected_level, text, idempotency_key)

    async def return_for_revision(
        self,
        request_id: UUID,
        *,
        expected_level: int,
        reason: str,
        idempotency_key: UUID | None = None,
    ) -> ApprovalOutcome:
        text = _clean_text(reason, minimum=MIN_REASON)
        if text is None:
            raise ReasonRequired()
        return await self._decide(request_id, "return", expected_level, text, idempotency_key)

    async def _open(self, request_id: UUID) -> tuple[ApprovalRequest, Any, ApprovalSpec]:
        """Kunci dokumen lalu request (urutan tetap). Tidak ada/tenant lain/di luar scope = 404."""
        peek = await self.requests.get(request_id)
        if peek is None:
            raise RecordNotFound()
        model = model_for(peek.document_type)
        spec = spec_of(model)
        if model is None or spec is None:
            raise DocumentTypeUnknown()
        doc = await _DocumentRepository(self.session, model).locked(peek.document_id)
        if doc is None:
            raise RecordNotFound()
        request = await self.requests.locked(request_id)
        if request is None:
            raise RecordNotFound()
        return request, doc, spec

    async def _replay(
        self,
        key: UUID | None,
        request: ApprovalRequest,
        action: str,
        actor: UUID,
        level_no: int,
        comment: str | None,
        document_status: str,
    ) -> ApprovalOutcome | None:
        if key is None:
            return None
        prior = await self.actions.by_key(key)
        if prior is None:
            return None
        if (
            prior.request_id != request.id
            or prior.action != action
            or prior.actor_user_id != actor
            or prior.level_no != level_no
            or (prior.comment or None) != comment
        ):
            raise IdempotencyMismatch()
        # Status dokumen saat ini: bisa sudah berubah lagi sejak aksi pertama.
        return ApprovalOutcome(request, document_status, replayed=True)

    async def _authorize_actor(
        self,
        request: ApprovalRequest,
        doc: Any,
        spec: ApprovalSpec,
        actor: UUID,
        prior_actions: list[ApprovalAction] | None = None,
        known: _KnownApprovers | None = None,
    ) -> None:
        """`known`: penyetuju yang sudah dihitung dalam satu pembacaan daftar; bukan untuk aksi."""
        level = self._current_level(request)
        scope = self._doc_scope(spec, doc)
        key = (json.dumps(level, sort_keys=True, default=str), scope)
        if known is None or key not in known:
            approvers = await resolvers.resolve_approvers(self.session, level, scope)
            if known is not None:
                known[key] = approvers
        else:
            approvers = known[key]
        if actor not in approvers:
            raise NotApprover()
        if actor == request.submitted_by or actor in content_editors(doc):
            raise SelfApproval()
        if prior_actions is None:
            prior_actions = await self.actions.for_request(request.id)
        for prior in prior_actions:
            if prior.action == "approve" and prior.actor_user_id == actor:
                raise SelfApproval()  # empat mata: tak boleh dua jenjang oleh orang yang sama

    @staticmethod
    def _doc_scope(spec: ApprovalSpec, doc: Any) -> resolvers.DocScope:
        """Company/cabang/gudang dokumen (via `__scope_columns__`, cadangan: `ApprovalSpec`)."""
        cols: Mapping[str, str] = getattr(type(doc), "__scope_columns__", {})
        company = getattr(doc, cols.get("company", spec.company_column), None)
        branch_attr = cols.get("branch") or spec.context.get("branch_id")
        branch = getattr(doc, branch_attr, None) if branch_attr else None
        wh_attr = cols.get("warehouse")
        warehouse = getattr(doc, wh_attr, None) if wh_attr else None
        return resolvers.DocScope(company, branch, warehouse)

    @staticmethod
    def _current_level(request: ApprovalRequest) -> dict[str, Any]:
        for level in request.route_snapshot:
            if level["level_no"] == request.current_level:
                return dict(level)
        raise FlowInvalid()

    async def _decide(
        self,
        request_id: UUID,
        action: str,
        expected_level: int,
        comment: str | None,
        key: UUID | None,
    ) -> ApprovalOutcome:
        actor = _actor()
        request, doc, spec = await self._open(request_id)
        status = getattr(doc, spec.status_column)
        replay = await self._replay(key, request, action, actor, expected_level, comment, status)
        if replay is not None:
            return replay
        if request.status != "pending":
            raise NotPending()
        if expected_level != request.current_level:
            raise StaleLevel()
        await self._authorize_actor(request, doc, spec, actor)

        level_no = request.current_level
        await self._log(request, action, actor, level_no=level_no, comment=comment, key=key)
        now = datetime.now(UTC)
        outcome = ApprovalOutcome(request, "pending")
        if action == "approve":
            if level_no >= request.level_count:
                request.status = "approved"
                request.decided_at = now
                setattr(doc, EDITORS_COLUMN, [])  # isinya sudah dinilai orang (#310)
                await self._set_status(doc, spec, "approved")
                outcome.document_status = "approved"
                await self._notify_submitter(outcome, ev.APPROVED, request, spec, doc, actor)
            else:
                request.current_level = level_no + 1
                await self.session.flush()
                await self._notify_requested(outcome, request, spec, doc, actor)
            audit_action, label = "approve", "approve"
        elif action == "reject":
            request.status = "rejected"
            request.decided_at = now
            await self._set_status(doc, spec, "rejected")
            outcome.document_status = "rejected"
            await self._notify_submitter(outcome, ev.REJECTED, request, spec, doc, actor)
            audit_action, label = "reject", "reject"
        else:
            request.status = "returned"
            request.decided_at = now
            await self._set_status(doc, spec, "returned")
            outcome.document_status = "returned"
            await self._notify_submitter(outcome, ev.RETURNED, request, spec, doc, actor)
            audit_action, label = "status_change", "return"
        await self.session.flush()
        await self._audit(request, audit_action, label, actor, level_no=level_no, comment=comment)
        return outcome

    async def comment(self, request_id: UUID, text: str) -> ApprovalOutcome:
        actor = _actor()
        body = _clean_text(text, minimum=1)
        if body is None:
            raise CommentInvalid()
        request, doc, spec = await self._open(request_id)
        if request.status != "pending":
            raise NotPending()
        prior = await self.actions.for_request(request.id)
        acted = _deciders(prior)
        if not await self._may_comment(request, doc, spec, actor, prior):
            raise NotApprover()
        await self._log(
            request, "comment", actor, level_no=request.current_level, comment=body, key=None
        )
        await self._audit(
            request, "status_change", "comment", actor, level_no=request.current_level, comment=body
        )
        outcome = ApprovalOutcome(request, request_document_status(request))
        recipients = {request.submitted_by, *acted} - {actor}
        await self._push(outcome, ev.COMMENTED, recipients, request, spec, doc, actor)
        return outcome

    async def _may_comment(
        self,
        request: ApprovalRequest,
        doc: Any,
        spec: ApprovalSpec,
        actor: UUID,
        prior: list[ApprovalAction],
    ) -> bool:
        if actor == request.submitted_by or actor in _deciders(prior):
            return True
        scope = self._doc_scope(spec, doc)
        for level in request.route_snapshot:
            if actor in await resolvers.resolve_approvers(self.session, level, scope):
                return True
        return False

    async def cancel(
        self, request_id: UUID, *, reason: str | None = None, manage: bool = False
    ) -> ApprovalOutcome:
        """Batalkan request `pending`; dokumen kembali `draft` (tidak pernah `approved`).

        Boleh: pengaju (alasan opsional), atau pengelola alur (`manage` = pemegang
        `core.approval.configure`, dicek pemanggil) atas dokumen dalam scope-nya. Untuk pengelola
        alasan wajib dan pengaju diberi tahu (Keputusan PO 29 Des 2026, #16).
        """
        actor = _actor()
        request, doc, spec = await self._open(request_id)
        own = actor == request.submitted_by
        if not own and not manage:
            raise NotApprover()
        if request.status != "pending":
            raise NotPending()
        text = _clean_text(reason, minimum=0 if own else MIN_REASON)
        if text is None and not own:
            raise ReasonRequired()
        request.status = "cancelled"
        request.decided_at = datetime.now(UTC)
        await self._set_status(doc, spec, "draft")  # kembali bisa diedit & diajukan ulang
        await self._log(
            request, "cancel", actor, level_no=request.current_level, comment=text, key=None
        )
        await self._audit(
            request, "status_change", "cancel", actor, level_no=request.current_level, comment=text
        )
        outcome = ApprovalOutcome(request, "draft")
        if not own:
            await self._notify_submitter(outcome, ev.CANCELLED, request, spec, doc, actor)
        return outcome

    # =============================================================== baca (HTTP B1)
    async def flow_tree(self, flow_id: UUID) -> "FlowTree":
        """Flow + semua versi + route + level (404 bila tak ada/tenant lain/di luar scope)."""
        flow = await self.flows.get(flow_id)
        if flow is None:
            raise RecordNotFound()
        versions: list[VersionTree] = []
        for version in await self.versions.for_flow(flow_id):
            routes: list[RouteTree] = []
            for route in await self.routes.for_version(version.id):
                routes.append(RouteTree(route, await self.levels.for_route(route.id)))
            versions.append(VersionTree(version, routes))
        return FlowTree(flow, versions)

    async def hidden_conditions(
        self, tree: "FlowTree", audience: FieldAudience | None
    ) -> frozenset[UUID]:
        """Route yang syaratnya memakai field yang tidak boleh dilihat pembaca (#410). Field yang
        definisinya sudah hilang ikut dianggap tersembunyi: pembatasannya tidak diketahui lagi."""
        keys = {
            r.route.id: _custom_keys(r.route.condition) for v in tree.versions for r in v.routes
        }
        wanted = frozenset().union(*keys.values())
        if not wanted:
            return frozenset()
        model_key = getattr(model_for(tree.flow.document_type), "__custom_fields_model__", None)
        closed = wanted
        if model_key is not None:
            unknown, hidden = await CustomFieldService(self.session).screen_keys(
                model_key, wanted, audience
            )
            closed = unknown | hidden
        return frozenset(route_id for route_id, used in keys.items() if used & closed)

    async def get_request(self, request_id: UUID, permissions: Collection[str]) -> RequestView:
        """Request + log aksi. Dokumen induk wajib dalam scope aktor, dan aktor berizin melihat
        jenis datanya (#310). Selama masih menunggu, juga yang harus menanganinya: pengaju,
        penyetuju, dan pengelola alur (untuk membatalkan, #16). Selain itu 404 yang sama dengan
        request yang tidak ada."""
        request = await self.requests.get(request_id)
        if request is None:
            raise RecordNotFound()
        model = model_for(request.document_type)
        spec = spec_of(model)
        if model is None or spec is None:
            raise RecordNotFound()
        doc = await _DocumentRepository(self.session, model).get(request.document_id)
        if doc is None:
            raise RecordNotFound()
        actions = await self.actions.for_request(request.id)
        # Modul dinilai di perusahaan dokumennya: pemanggil boleh tanpa company aktif (#358).
        allowed = await self._may_view(request.document_type, permissions, request.company_id)
        if not allowed and request.status == "pending":
            allowed = APPROVAL_CONFIGURE in permissions or await self._may_comment(
                request, doc, spec, _actor(), actions
            )
        if not allowed:
            raise RecordNotFound()
        return RequestView(
            request,
            actions,
            _doc_label(doc, spec),
            _doc_link(doc, spec, request.company_id),
            await self._files_deleted(request, model),
        )

    async def _files_deleted(self, request: ApprovalRequest, model: type[BaseRecord]) -> int:
        """Penyetuju bisa saja sudah menilai berkas yang kini hilang (#335)."""
        files: str | None = getattr(model, "__attachment_parent__", None)
        since = await self.requests.judged_since(request) if files else None
        if files is None or since is None:
            return 0
        return await count_deleted_files(
            self.session, files, request.document_id, after=since, until=request.submitted_at
        )

    async def _may_view(
        self, document_type: str, permissions: Collection[str], company_id: UUID | None = None
    ) -> bool:
        """Izin lihat jenis data itu, dan modulnya aktif. Jenis data yang tidak menyatakan izin
        lihatnya (`view_permission` atau `__ui__`) ditolak."""
        model = model_for(document_type)
        spec = spec_of(model)
        ui: ModelUI | None = getattr(model, "__ui__", None)
        needed = spec.view_permission if spec else None
        if needed is None and ui is not None:
            needed = permission_code(ui, "view")
        if needed is None or needed not in permissions:
            return False
        return await module_enabled(self.session, needed.split(".")[0], company_id=company_id)

    async def abilities(
        self, request: ApprovalRequest, prior: list[ApprovalAction], *, manage: bool
    ) -> RequestAbilities:
        """Aksi yang tersedia bagi aktor, dengan aturan yang sama seperti saat aksi dijalankan."""
        model = model_for(request.document_type)
        spec = spec_of(model)
        if request.status != "pending" or model is None or spec is None:
            return RequestAbilities()
        doc = await _DocumentRepository(self.session, model).get(request.document_id)
        if doc is None:
            return RequestAbilities()
        actor = _actor()
        try:
            await self._authorize_actor(request, doc, spec, actor, prior)
            can_decide = True
        except (NotApprover, SelfApproval, FlowInvalid):
            can_decide = False
        own = actor == request.submitted_by
        return RequestAbilities(
            can_decide=can_decide,
            can_comment=await self._may_comment(request, doc, spec, actor, prior),
            cancel_as="submitter" if own else "manager" if manage else None,
        )

    async def _pending_query(self, document_type: str | None) -> sa.Select[ApprovalRequest]:
        """Request `pending` terlama dulu; dokumennya terlihat aktor (company aktif & scope)."""
        documents: dict[str, tuple[Any, sa.Select[Any]]] = {}
        for found in await self.requests.pending_types(document_type):
            model = model_for(found)
            if model is not None:
                documents[found] = (model, _DocumentRepository(self.session, model).select())
        return self.requests.pending_of(documents)

    async def _with_documents(self, requests: Sequence[ApprovalRequest]) -> list[_Pending]:
        """Muat sekali: dokumen per jenis & log aksi semua request (tanpa N+1)."""
        docs: dict[tuple[str, UUID], Any] = {}
        for doc_type in {r.document_type for r in requests}:
            model = model_for(doc_type)
            if model is None:
                continue
            ids = [r.document_id for r in requests if r.document_type == doc_type]
            repo = _DocumentRepository(self.session, model)
            for doc in (await self.session.scalars(repo.select().where(model.id.in_(ids)))).all():
                docs[(doc_type, doc.id)] = doc
        by_request: dict[UUID, list[ApprovalAction]] = {}
        for action in await self.actions.for_requests([r.id for r in requests]):
            by_request.setdefault(action.request_id, []).append(action)
        found: list[_Pending] = []
        for request in requests:
            doc = docs.get((request.document_type, request.document_id))
            spec = spec_of(model_for(request.document_type))
            if doc is not None and spec is not None:
                found.append((request, doc, spec, by_request.get(request.id, [])))
        return found

    async def pending(
        self, *, page: int, page_size: int, document_type: str | None = None
    ) -> tuple[list[PendingRequest], bool]:
        """Semua request `pending` dalam scope aktor (pengelola alur), terlama dulu; has_more.

        `has_approver=False` = tak ada lagi yang sah memutuskan jenjang berjalan (mis. approver
        nonaktif), jadi request hanya bisa dibatalkan.
        """
        stmt = await self._pending_query(document_type)
        page_rows = stmt.offset((page - 1) * page_size).limit(page_size + 1)
        requests = (await self.session.scalars(page_rows)).all()
        rows = await self._with_documents(requests[:page_size])
        items = [
            PendingRequest(
                request,
                _doc_label(doc, spec),
                _doc_link(doc, spec, request.company_id),
                bool(await self._eligible(request, doc, spec, prior)),
            )
            for request, doc, spec, prior in rows
        ]
        return items, len(requests) > page_size

    async def _eligible(
        self,
        request: ApprovalRequest,
        doc: Any,
        spec: ApprovalSpec,
        prior: list[ApprovalAction],
    ) -> set[UUID]:
        """Approver jenjang berjalan yang lolos larangan self-approval & empat mata."""
        try:
            level = self._current_level(request)
        except FlowInvalid:
            return set()
        approvers = await resolvers.resolve_approvers(
            self.session, level, self._doc_scope(spec, doc)
        )
        approved = {a.actor_user_id for a in prior if a.action == "approve"}
        return set(approvers) - approved - {request.submitted_by} - content_editors(doc)

    async def inbox(
        self, *, page: int, page_size: int, document_type: str | None = None
    ) -> tuple[list[_InboxRow], bool, bool]:
        """Request `pending` yang SAAT INI boleh diputuskan aktor: (baris, has_more, truncated).

        Memakai aturan yang sama dengan aksi (`_authorize_actor`: resolver level berjalan,
        bukan pengaju/pembuat, empat mata). Dokumen di luar scope aktor dan pengajuan aktor sendiri
        disaring di SQL. Penyetuju dihitung per request, jadi pemeriksaan berhenti setelah
        `INBOX_SCAN_LIMIT` request terlama; `truncated` = masih ada yang belum diperiksa.
        """
        actor = _actor()
        wanted = page * page_size + 1
        found: list[_InboxRow] = []
        known: _KnownApprovers = {}
        pending = await self._pending_query(document_type)
        stmt = pending.where(ApprovalRequest.submitted_by != actor)
        order = sa.tuple_(ApprovalRequest.submitted_at, ApprovalRequest.id)
        checked, more = 0, True
        while more and checked < INBOX_SCAN_LIMIT and len(found) < wanted:
            size = min(INBOX_BATCH, INBOX_SCAN_LIMIT - checked)
            batch = (await self.session.scalars(stmt.limit(size + 1))).all()
            more, batch = len(batch) > size, batch[:size]
            for request, doc, spec, prior in await self._with_documents(batch):
                try:
                    await self._authorize_actor(request, doc, spec, actor, prior, known)
                except (NotApprover, SelfApproval, FlowInvalid):
                    continue
                link = _doc_link(doc, spec, request.company_id)
                found.append((request, _doc_label(doc, spec), link))
            if more:
                checked += size
                last = batch[-1]
                stmt = pending.where(
                    ApprovalRequest.submitted_by != actor,
                    order > sa.tuple_(sa.literal(last.submitted_at), sa.literal(last.id)),
                )
        start = (page - 1) * page_size
        has_more = len(found) >= wanted
        return found[start : start + page_size], has_more, more and not has_more

    async def history(
        self, document_type: str, document_id: UUID, permissions: Collection[str]
    ) -> list[ApprovalAction]:
        model = model_for(document_type)
        if model is None:
            raise DocumentTypeUnknown()
        # Sebelum memuat dokumennya: jawabannya sama untuk id yang ada maupun tidak (#310).
        if not await self._may_view(document_type, permissions):
            raise PermissionDenied()
        # Visibilitas aktor (tenant/company/scope) atas dokumen dicek lebih dulu.
        if await _DocumentRepository(self.session, model).get(document_id) is None:
            raise RecordNotFound()
        stmt = self.requests.select().where(
            ApprovalRequest.document_type == document_type,
            ApprovalRequest.document_id == document_id,
        )
        ids = [r.id for r in (await self.session.scalars(stmt)).all()]
        return await self.actions.for_requests(ids)

    # =============================================================== internal
    async def _set_status(self, doc: Any, spec: ApprovalSpec, status: str) -> None:
        with engine_transition():
            setattr(doc, spec.status_column, status)
            await self.session.flush()

    async def _log(
        self,
        request: ApprovalRequest,
        action: str,
        actor: UUID,
        *,
        level_no: int | None,
        comment: str | None,
        key: UUID | None,
    ) -> None:
        try:
            await self.actions.create(
                {
                    "request_id": request.id,
                    "level_no": level_no,
                    "action": action,
                    "actor_user_id": actor,
                    "comment": comment,
                    "idempotency_key": key,
                }
            )
        except IntegrityError as exc:  # balapan kunci idempotensi lintas request
            raise IdempotencyMismatch() from exc

    async def _audit(
        self,
        request: ApprovalRequest,
        audit_action: str,
        label: str,
        actor: UUID,
        *,
        level_no: int | None,
        comment: str | None,
    ) -> None:
        await record_event(
            self.session,
            audit_action,
            entity_type=request.document_type,
            entity_id=request.document_id,
            company_id=request.company_id,
            actor_user_id=actor,
            details={
                "request_id": str(request.id),
                "level_no": level_no,
                "approval_action": label,
                "comment_len": len(comment) if comment else 0,
            },
        )

    async def _payload(
        self, request: ApprovalRequest, spec: ApprovalSpec, doc: Any, actor: UUID
    ) -> tuple[dict[str, Any], str | None]:
        names = await member_display_names(self.session, [actor])
        payload = {
            "document_type": spec.document_type,
            "document_label": _doc_label(doc, spec) or str(doc.id),
            "actor_name": names.get(actor, ""),
            "request_id": str(request.id),
        }
        return payload, _doc_link(doc, spec, request.company_id)

    async def _push(
        self,
        outcome: ApprovalOutcome,
        event_type: str,
        recipients: set[UUID],
        request: ApprovalRequest,
        spec: ApprovalSpec,
        doc: Any,
        actor: UUID,
    ) -> None:
        if not recipients:
            return
        payload, link = await self._payload(request, spec, doc, actor)
        outcome.notifications.append(
            PendingNotification(event_type, tuple(sorted(recipients)), payload, link)
        )

    async def _notify_submitter(
        self,
        outcome: ApprovalOutcome,
        event_type: str,
        request: ApprovalRequest,
        spec: ApprovalSpec,
        doc: Any,
        actor: UUID,
    ) -> None:
        await self._push(outcome, event_type, {request.submitted_by}, request, spec, doc, actor)

    async def _notify_requested(
        self,
        outcome: ApprovalOutcome,
        request: ApprovalRequest,
        spec: ApprovalSpec,
        doc: Any,
        actor: UUID,
    ) -> None:
        level = self._current_level(request)
        approvers = await resolvers.resolve_approvers(
            self.session, level, self._doc_scope(spec, doc)
        )
        # Pengaju dan penyunting dilarang memutuskan -> tak perlu diminta menyetujui.
        approvers -= {request.submitted_by} | content_editors(doc)
        await self._push(outcome, ev.REQUESTED, approvers, request, spec, doc, actor)

    async def dispatch(self, outcome: ApprovalOutcome) -> None:
        """Kirim notifikasi. WAJIB setelah commit aksi (ADR 0017); commit lagi sesudahnya."""
        if outcome.replayed or not outcome.notifications:
            return
        if self._notifier is None:
            raise RuntimeError("ApprovalService.dispatch requires a NotificationService")
        for n in outcome.notifications:
            await self._notifier.notify(n.event_type, n.recipients, n.payload, link=n.link)


async def last_approved_at(
    session: AsyncSession, document_type: str, document_id: UUID
) -> datetime | None:
    """Kapan dokumen ini terakhir disetujui orang (API publik). Persetujuan otomatis tidak punya
    permintaan, jadi tidak dihitung."""
    return await RequestRepository(session).last_approved_at(document_type, document_id)


def _deciders(actions: list[ApprovalAction]) -> set[UUID]:
    return {a.actor_user_id for a in actions if a.action in ("approve", "reject", "return")}


def _doc_label(doc: Any, spec: ApprovalSpec) -> str | None:
    label = getattr(doc, spec.label_column, None) if spec.label_column else None
    return str(label) if label else None


def _doc_link(doc: Any, spec: ApprovalSpec, company_id: UUID | None) -> str | None:
    """Tautan ke dokumen. `company` membuat web berpindah ke perusahaan dokumennya, juga dari
    notifikasi atau tab baru (#361)."""
    if not spec.link:
        return None
    link = spec.link.format(id=doc.id)
    return f"{link}{'&' if '?' in link else '?'}company={company_id}" if company_id else link


def request_document_status(request: ApprovalRequest) -> str:
    return {"cancelled": "draft"}.get(request.status, request.status)
