"""Role yang masih dibutuhkan alur persetujuan tidak boleh dihapus (#271, ADR 0008)."""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.modules.approval.models import (
    ApprovalFlow,
    ApprovalFlowLevel,
    ApprovalFlowRoute,
    ApprovalFlowVersion,
    ApprovalRequest,
)
from app.modules.iam.role_usage import register_role_usage


async def role_in_approval(session: AsyncSession, role_id: UUID) -> bool:
    """Versi draf/terbit (juga pada alur nonaktif: bisa diaktifkan lagi) atau permintaan yang masih
    menunggu. Permintaan memakai snapshot-nya sendiri, jadi versinya boleh sudah `retired`."""
    tenant_id = await ensure_tenant_bound(session)
    levels = (
        sa.select(ApprovalFlowLevel.id)
        .join(ApprovalFlowRoute, ApprovalFlowRoute.id == ApprovalFlowLevel.route_id)
        .join(ApprovalFlowVersion, ApprovalFlowVersion.id == ApprovalFlowRoute.version_id)
        .join(ApprovalFlow, ApprovalFlow.id == ApprovalFlowVersion.flow_id)
        .where(
            ApprovalFlowLevel.tenant_id == tenant_id,
            ApprovalFlowLevel.approver_role_id == role_id,
            ApprovalFlowVersion.status.in_(("draft", "published")),
            *(
                model.deleted_at.is_(None)
                for model in (
                    ApprovalFlowLevel,
                    ApprovalFlowRoute,
                    ApprovalFlowVersion,
                    ApprovalFlow,
                )
            ),
        )
    )
    pending = sa.select(ApprovalRequest.id).where(
        ApprovalRequest.tenant_id == tenant_id,
        ApprovalRequest.status == "pending",
        ApprovalRequest.deleted_at.is_(None),
        ApprovalRequest.route_snapshot.contains([{"role_id": str(role_id)}]),
    )
    return bool(await session.scalar(sa.select(sa.or_(levels.exists(), pending.exists()))))


def register_approval_role_usage() -> None:
    register_role_usage("approval", role_in_approval)
