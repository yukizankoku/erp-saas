"""Alur persetujuan yang memakai satu field kustom di syaratnya (#410, ADR 0018 §2)."""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.approval import model_for
from app.modules.approval.conditions import CUSTOM_PREFIX, condition_fields
from app.modules.approval.models import ApprovalFlow, ApprovalFlowRoute, ApprovalFlowVersion


async def flows_using_field(
    session: AsyncSession, model_key: str, field_key: str, company_id: UUID | None
) -> list[str]:
    """Nama alur yang versi terbitnya memakai field ini, juga alur nonaktif (bisa diaktifkan lagi).
    Draf tidak dihitung: syarat barunya diperiksa saat terbit. `company_id` = hanya alur yang
    berlaku untuk company itu (miliknya dan milik tenant); membaca seluruh tenant, bukan scope."""
    tenant_id = await ensure_tenant_bound(session)
    stmt = (
        sa.select(ApprovalFlow.name, ApprovalFlow.document_type, ApprovalFlowRoute.condition)
        .join(ApprovalFlowVersion, ApprovalFlowVersion.flow_id == ApprovalFlow.id)
        .join(ApprovalFlowRoute, ApprovalFlowRoute.version_id == ApprovalFlowVersion.id)
        .where(
            ApprovalFlow.tenant_id == tenant_id,
            ApprovalFlowVersion.status == "published",
            ApprovalFlowRoute.condition.is_not(None),
            *(
                m.deleted_at.is_(None)
                for m in (ApprovalFlow, ApprovalFlowVersion, ApprovalFlowRoute)
            ),
        )
    )
    if company_id is not None:
        stmt = stmt.where(
            sa.or_(ApprovalFlow.company_id.is_(None), ApprovalFlow.company_id == company_id)
        )
    name = f"{CUSTOM_PREFIX}{field_key}"
    return sorted(
        {
            flow
            for flow, document_type, condition in await session.execute(stmt)
            if getattr(model_for(document_type), "__custom_fields_model__", None) == model_key
            and condition is not None
            and name in condition_fields(condition)
        }
    )
