"""Repository approval (semua query ter-scope tenant lewat `TenantRepository`)."""

from uuid import UUID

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


class FlowRepository(TenantRepository[ApprovalFlow]):
    model = ApprovalFlow

    async def candidates(
        self, document_type: str, company_id: UUID | None, *, active_only: bool = False
    ) -> list[ApprovalFlow]:
        """Flow untuk jenis dokumen: company spesifik dulu, lalu `company_id IS NULL`."""
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(ApprovalFlow.document_type == document_type)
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
        )
        return list((await self.session.scalars(stmt)).all())


class RequestRepository(TenantRepository[ApprovalRequest]):
    model = ApprovalRequest

    async def pending_for(self, document_type: str, document_id: UUID) -> ApprovalRequest | None:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(
            ApprovalRequest.document_type == document_type,
            ApprovalRequest.document_id == document_id,
            ApprovalRequest.status == "pending",
        )
        return (await self.session.scalars(stmt)).one_or_none()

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
