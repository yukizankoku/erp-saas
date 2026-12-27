"""Endpoint `/api/v1/tenant/plan` (ADR 0020 §9). Controller tipis; hanya tenant di token."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.iam.markers import allow_when_archived
from app.core.plans.service import EntitlementService
from app.modules.iam.access import AccessContext, require_permission
from app.modules.plans import jobs as _jobs  # noqa: F401  (mendaftarkan job & jenis notifikasi)
from app.modules.plans.permissions import PLAN_VIEW
from app.modules.plans.schemas import TenantPlanRead
from app.modules.plans.service import PlanOverviewService

router = APIRouter(prefix="/tenant", tags=["plans"])

# `company="none"`: paket & pemakaian milik tenant, `X-Company-Id` tak berpengaruh.
View = Annotated[AccessContext, Depends(require_permission(PLAN_VIEW, company="none"))]


@router.get("/plan", response_model=TenantPlanRead)
@allow_when_archived  # tenant diarsipkan tetap melihat paket & tawaran upgrade (ADR 0020 §6)
async def get_tenant_plan(
    _: View,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TenantPlanRead:
    service = PlanOverviewService(
        session,
        EntitlementService(session),
        pending_ttl_seconds=settings.attachment_pending_ttl_seconds,
    )
    return await service.overview()
