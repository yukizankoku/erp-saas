"""Repository approval (semua query ter-scope tenant lewat `TenantRepository`)."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from app.core.tenancy.context import get_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.repository import TenantRepository
from app.modules.approval.models import (
    ApprovalAction,
    ApprovalFlow,
    ApprovalFlowLevel,
    ApprovalFlowRoute,
    ApprovalFlowVersion,
    ApprovalRequest,
)

PARKED_LEVEL_NO = 1_000_000  # jauh di atas batas API (50)


def _company_visible(stmt: sa.Select[Any], model: Any) -> sa.Select[Any]:
    """Visibilitas company untuk kolom `company_id` nullable (pola `RateRepository.select`).

    Baris tenant-wide (company NULL) terlihat; baris company hanya bila company ada di scope user
    (`all` = semua) dan, bila `X-Company-Id` aktif, sama dengan company aktif. Tanpa konteks/scope:
    hanya baris tenant-wide (fail-closed, ADR 0008 §6).
    """
    ctx = get_context()
    scope = ctx.scope if ctx is not None else None
    if scope is None:
        return stmt.where(model.company_id.is_(None))
    allowed: sa.ColumnElement[bool] = model.company_id.is_(None)
    if ctx is not None and ctx.company_id is not None:
        if scope.all or ctx.company_id in scope.visible_companies:
            allowed = sa.or_(allowed, model.company_id == ctx.company_id)
    elif scope.all:
        return stmt
    elif scope.visible_companies:
        allowed = sa.or_(allowed, model.company_id.in_(scope.visible_companies))
    return stmt.where(allowed)


class FlowRepository(TenantRepository[ApprovalFlow]):
    model = ApprovalFlow

    def select(self) -> sa.Select[ApprovalFlow]:
        return _company_visible(super().select(), ApprovalFlow)

    async def candidates(
        self, document_type: str, company_id: UUID | None, *, active_only: bool = False
    ) -> list[ApprovalFlow]:
        """Flow untuk jenis dokumen: company spesifik dulu, lalu `company_id IS NULL`."""
        await ensure_tenant_bound(self.session)
        # Pemilihan alur oleh engine tak boleh bergantung pada scope pengaju (bukan tampilan UI):
        # alur tak terlihat yang dianggap "tak ada" akan membuat dokumen disetujui otomatis.
        stmt = TenantRepository.select(self).where(ApprovalFlow.document_type == document_type)
        if active_only:
            stmt = stmt.where(ApprovalFlow.is_active.is_(True))
        rows = list((await self.session.scalars(stmt)).all())
        return sorted(rows, key=lambda f: 0 if f.company_id is not None else 1)


class VersionRepository(TenantRepository[ApprovalFlowVersion]):
    model = ApprovalFlowVersion

    async def for_flow(self, flow_id: UUID) -> list[ApprovalFlowVersion]:
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(ApprovalFlowVersion.flow_id == flow_id)
            .order_by(ApprovalFlowVersion.version_no)
        )
        return list((await self.session.scalars(stmt)).all())

    async def locked(self, version_id: UUID) -> ApprovalFlowVersion | None:
        """`SELECT ... FOR UPDATE` baris versi (serialisasi ubah/publish)."""
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(ApprovalFlowVersion.id == version_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(stmt)).one_or_none()

    async def published(self, flow_id: UUID) -> ApprovalFlowVersion | None:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(
            ApprovalFlowVersion.flow_id == flow_id, ApprovalFlowVersion.status == "published"
        )
        return (await self.session.scalars(stmt)).one_or_none()


class RouteRepository(TenantRepository[ApprovalFlowRoute]):
    model = ApprovalFlowRoute

    async def for_version(self, version_id: UUID) -> list[ApprovalFlowRoute]:
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(ApprovalFlowRoute.version_id == version_id)
            .order_by(ApprovalFlowRoute.priority)
            .execution_options(populate_existing=True)
        )
        return list((await self.session.scalars(stmt)).all())


class LevelRepository(TenantRepository[ApprovalFlowLevel]):
    model = ApprovalFlowLevel

    async def for_route(self, route_id: UUID) -> list[ApprovalFlowLevel]:
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(ApprovalFlowLevel.route_id == route_id)
            .order_by(ApprovalFlowLevel.level_no)
            .execution_options(populate_existing=True)
        )
        return list((await self.session.scalars(stmt)).all())

    async def park(self, level: ApprovalFlowLevel) -> None:
        """Lepas nomor jenjang sementara (indeks unik tak bisa ditunda) agar dua jenjang bisa
        bertukar. Statement langsung: nilai antara ini tidak masuk audit maupun `version`, dan
        objek di sesi tetap memuat nomor lamanya."""
        await self.session.execute(
            sa.update(ApprovalFlowLevel)
            .where(ApprovalFlowLevel.id == level.id)
            .values(level_no=PARKED_LEVEL_NO)
            .execution_options(synchronize_session=False)
        )


class RequestRepository(TenantRepository[ApprovalRequest]):
    model = ApprovalRequest

    def select(self) -> sa.Select[ApprovalRequest]:
        return _company_visible(super().select(), ApprovalRequest)

    async def pending_types(self, document_type: str | None = None) -> list[str]:
        """Jenis dokumen yang punya request menunggu."""
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(ApprovalRequest.status == "pending")
        if document_type:
            stmt = stmt.where(ApprovalRequest.document_type == document_type)
        types = stmt.with_only_columns(ApprovalRequest.document_type).distinct()
        return list((await self.session.scalars(types)).all())

    def pending_of(
        self, documents: Mapping[str, tuple[Any, sa.Select[Any]]]
    ) -> sa.Select[ApprovalRequest]:
        """Request menunggu, terlama dulu, yang dokumennya ada di `documents`: jenis -> (model,
        query dokumen yang terlihat aktor). Disaring di SQL, jadi `LIMIT` hanya menghitung baris
        yang memang boleh dilihat (#361)."""
        visible = [
            sa.and_(
                ApprovalRequest.document_type == document_type,
                query.where(model.id == ApprovalRequest.document_id)
                .correlate(ApprovalRequest)
                .exists(),
            )
            for document_type, (model, query) in documents.items()
        ]
        return (
            self.select()
            .where(ApprovalRequest.status == "pending", sa.or_(sa.false(), *visible))
            .order_by(ApprovalRequest.submitted_at, ApprovalRequest.id)
        )

    async def pending_for(self, document_type: str, document_id: UUID) -> ApprovalRequest | None:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(
            ApprovalRequest.document_type == document_type,
            ApprovalRequest.document_id == document_id,
            ApprovalRequest.status == "pending",
        )
        return (await self.session.scalars(stmt)).one_or_none()

    async def last_approved_at(self, document_type: str, document_id: UUID) -> datetime | None:
        """Tanpa saringan company: pemanggil sudah memeriksa akses ke dokumennya."""
        await ensure_tenant_bound(self.session)
        stmt = (
            super()
            .select()
            .where(
                ApprovalRequest.document_type == document_type,
                ApprovalRequest.document_id == document_id,
                ApprovalRequest.status == "approved",
            )
            .with_only_columns(sa.func.max(ApprovalRequest.decided_at))
        )
        found: datetime | None = await self.session.scalar(stmt)
        return found

    async def judged_since(self, request: ApprovalRequest) -> datetime | None:
        """Persetujuan terakhir oleh orang sebelum `request`, atau pengajuan pertama bila belum
        pernah disetujui; None bila `request` sendiri yang pertama. Pengajuan yang dibatalkan tidak
        menggeser titik ini, jadi pengaju tidak bisa meresetnya."""
        await ensure_tenant_bound(self.session)
        approved = sa.func.max(ApprovalRequest.decided_at).filter(
            ApprovalRequest.status == "approved"
        )
        stmt = (
            super()
            .select()
            .where(
                ApprovalRequest.document_type == request.document_type,
                ApprovalRequest.document_id == request.document_id,
                ApprovalRequest.submitted_at < request.submitted_at,
            )
            .with_only_columns(
                sa.func.coalesce(approved, sa.func.min(ApprovalRequest.submitted_at))
            )
        )
        found: datetime | None = await self.session.scalar(stmt)
        return found

    async def locked(self, request_id: UUID) -> ApprovalRequest | None:
        """`SELECT ... FOR UPDATE` (urutan kunci: dokumen dulu, lalu request)."""
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(ApprovalRequest.id == request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(stmt)).one_or_none()


class ActionRepository(TenantRepository[ApprovalAction]):
    model = ApprovalAction

    async def by_key(self, key: UUID) -> ApprovalAction | None:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(ApprovalAction.idempotency_key == key)
        return (await self.session.scalars(stmt)).one_or_none()

    async def for_request(self, request_id: UUID) -> list[ApprovalAction]:
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select().where(ApprovalAction.request_id == request_id).order_by(ApprovalAction.id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def for_requests(self, request_ids: list[UUID]) -> list[ApprovalAction]:
        await ensure_tenant_bound(self.session)
        if not request_ids:
            return []
        stmt = (
            self.select()
            .where(ApprovalAction.request_id.in_(request_ids))
            .order_by(ApprovalAction.id)
        )
        return list((await self.session.scalars(stmt)).all())


__all__ = [
    "ActionRepository",
    "FlowRepository",
    "LevelRepository",
    "RequestRepository",
    "RouteRepository",
    "VersionRepository",
]
