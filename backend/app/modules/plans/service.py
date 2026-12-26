"""Ringkasan paket tenant aktif: batas (port `Entitlements`) + pemakaian (ADR 0020 §4, §5).

Pemakaian dihitung lewat fungsi publik modul pemilik data; modul ini tidak meng-query tabelnya.
"""

from dataclasses import asdict

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ports.entitlements import Entitlements
from app.framework.attachments.service import attachment_usage_bytes
from app.modules.iam.services import count_active_members
from app.modules.org.services import count_org_units
from app.modules.plans.schemas import PlanLimits, PlanUsage, TenantPlanRead


class PlanOverviewService:
    def __init__(
        self, session: AsyncSession, entitlements: Entitlements, *, pending_ttl_seconds: int
    ) -> None:
        self._session = session
        self._entitlements = entitlements
        self._pending_ttl_seconds = pending_ttl_seconds

    async def overview(self) -> TenantPlanRead:
        plan = await self._entitlements.current()
        limits = asdict(plan.limits)
        limits["modules"] = sorted(plan.limits.modules)
        org = await count_org_units(self._session)
        usage = PlanUsage(
            users=await count_active_members(self._session),
            companies=org.companies,
            branches=org.branches,
            warehouses=org.warehouses,
            attachment_bytes=await attachment_usage_bytes(
                self._session, pending_ttl_seconds=self._pending_ttl_seconds
            ),
        )
        return TenantPlanRead.model_validate(
            {
                "plan_code": plan.plan_code,
                "status": plan.status,
                "trial_ends_at": plan.trial_ends_at,
                "limits": PlanLimits.model_validate(limits),
                "usage": usage,
            }
        )
