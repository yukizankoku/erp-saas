"""`EntitlementService`: implementasi port `Entitlements` (ADR 0020 §4). Baca saja, tanpa penegakan.

- Satu SELECT PK `tenant_plans WHERE tenant_id = <konteks>` per session; hasil di-cache di
  `session.info` (request-scoped, berkunci tenant). Tanpa cache lintas request/instance.
- Status efektif dihitung saat baca: `trial` yang sudah lewat `trial_ends_at` → `read_only`.
- Fail-closed: tanpa konteks tenant / tanpa baris / `plan_code` tak dikenal → semua batas 0, tanpa
  modul non-core, status `read_only`, log error. Tidak ada default "tanpa batas".
- `overrides`: kunci tak dikenal diabaikan + log error; nilai salah tipe → nilai katalog.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.plans.catalog import EMPTY_ENTITLEMENTS, LIMIT_KEYS, PLANS, STATUSES, Entitlements
from app.core.plans.models import TenantPlanAssignment
from app.core.ports.entitlements import TenantPlan
from app.core.tenancy.context import TenantContextMissing, require_tenant_id

logger = logging.getLogger(__name__)

CACHE_KEY = "plans.current"
READ_ONLY = "read_only"

FAIL_CLOSED_PLAN = TenantPlan(
    plan_code=None, status=READ_ONLY, trial_ends_at=None, limits=EMPTY_ENTITLEMENTS
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _valid_limit(value: Any) -> bool:
    # bool adalah subclass int: ditolak. None (tanpa batas) hanya dari katalog, bukan override.
    return type(value) is int and value >= 0


def apply_overrides(base: Entitlements, overrides: Any) -> Entitlements:
    """Gabungkan override yang valid ke entitlement katalog (murni, tanpa I/O)."""
    if not isinstance(overrides, Mapping):
        logger.error("plans: overrides is not an object, ignored")
        return base
    changes: dict[str, Any] = {}
    for key, value in overrides.items():
        if key in LIMIT_KEYS:
            if _valid_limit(value):
                changes[key] = value
            else:
                logger.error("plans: override %r has an invalid value, catalog value kept", key)
        elif key == "modules":
            if isinstance(value, list) and all(isinstance(v, str) for v in value):
                changes[key] = frozenset(value)
            else:
                logger.error("plans: override 'modules' has an invalid value, catalog value kept")
        else:
            logger.error("plans: unknown override key %r ignored", str(key)[:64])
    return replace(base, **changes) if changes else base


def effective_status(status: str, trial_ends_at: datetime | None, now: datetime) -> str:
    if status == "trial" and (trial_ends_at is None or now >= trial_ends_at):
        return READ_ONLY
    return status


class EntitlementService:
    """Implementasi `app.core.ports.entitlements.Entitlements` di atas `tenant_plans`."""

    def __init__(self, session: AsyncSession, *, now: Callable[[], datetime] = _utcnow) -> None:
        self._session = session
        self._now = now

    async def current(self) -> TenantPlan:
        try:
            tenant_id = require_tenant_id()
        except TenantContextMissing:
            logger.error("plans: no tenant context, entitlements fail closed")
            return FAIL_CLOSED_PLAN
        cached = self._session.info.get(CACHE_KEY)
        if cached is not None and cached[0] == tenant_id:
            plan: TenantPlan = cached[1]
            return plan
        plan = await self._load(tenant_id)
        self._session.info[CACHE_KEY] = (tenant_id, plan)
        return plan

    async def _load(self, tenant_id: Any) -> TenantPlan:
        t = TenantPlanAssignment
        row = (
            await self._session.execute(
                sa.select(t.plan_code, t.status, t.trial_ends_at, t.overrides).where(
                    t.tenant_id == tenant_id
                )
            )
        ).one_or_none()
        if row is None:
            logger.error("plans: tenant has no plan row, entitlements fail closed (%s)", tenant_id)
            return FAIL_CLOSED_PLAN
        catalog = PLANS.get(row.plan_code)
        if catalog is None or row.status not in STATUSES:
            logger.error(
                "plans: unknown plan code/status, entitlements fail closed (%s)", tenant_id
            )
            return FAIL_CLOSED_PLAN
        return TenantPlan(
            plan_code=catalog.code,
            status=effective_status(row.status, row.trial_ends_at, self._now()),
            trial_ends_at=row.trial_ends_at,
            limits=apply_overrides(catalog.entitlements, row.overrides),
        )

    async def limit(self, key: str) -> int | None:
        if key not in LIMIT_KEYS:
            raise KeyError(key)
        value: int | None = getattr((await self.current()).limits, key)
        return value

    async def allowed_modules(self) -> frozenset[str]:
        return (await self.current()).limits.modules
