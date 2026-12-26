"""`EntitlementService`: implementasi port `Entitlements` (ADR 0020 §4). Baca saja, tanpa penegakan.

- Satu SELECT PK `tenant_plans WHERE tenant_id = <konteks>` per transaksi; hasil di-cache di
  `session.info` (transaction-scoped, berkunci tenant) dan dibuang saat commit/rollback, termasuk
  `ROLLBACK TO SAVEPOINT` (bisa dibaca dari data yang dibatalkan). Tanpa cache lintas
  request/instance.
- Status efektif dihitung saat baca: `trial` yang sudah lewat `trial_ends_at` → `read_only`.
- Fail-closed: tanpa konteks tenant / tanpa baris / `plan_code` tak dikenal → semua batas 0, tanpa
  modul non-core, status `read_only`, log error. Tidak ada default "tanpa batas".
- `overrides`: kunci tak dikenal diabaikan + log error; nilai salah tipe → nilai katalog. `modules`
  disaring ke modul non-core terdaftar; nama tak dikenal/core diabaikan + log error.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.core.modules.registry import ModuleRegistry
from app.core.plans.catalog import EMPTY_ENTITLEMENTS, LIMIT_KEYS, PLANS, STATUSES, Entitlements
from app.core.plans.models import TenantPlanAssignment
from app.core.ports.entitlements import TenantPlan
from app.core.tenancy.context import TenantContextMissing, require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound

logger = logging.getLogger(__name__)

CACHE_KEY = "plans.current"
READ_ONLY = "read_only"
WRITABLE_STATUSES = frozenset({"trial", "active"})  # status efektif; trial habis → read_only
ARCHIVED_STATUSES = frozenset({"archived", "purge_pending"})
START_TRIAL_SQL = sa.text("SELECT platform_start_trial(:tenant_id)")

FAIL_CLOSED_PLAN = TenantPlan(
    plan_code=None, status=READ_ONLY, trial_ends_at=None, limits=EMPTY_ENTITLEMENTS
)


@event.listens_for(Session, "after_transaction_end")
def _drop_cache(session: Session, transaction: SessionTransaction) -> None:
    # Akhir transaksi terluar (commit/rollback/close): transaksi berikutnya membaca ulang.
    if transaction.parent is None:
        session.info.pop(CACHE_KEY, None)


@event.listens_for(Session, "after_soft_rollback")
def _drop_cache_on_rollback(session: Session, previous_transaction: SessionTransaction) -> None:
    # Termasuk rollback savepoint: nilai yang di-cache di dalamnya bisa sudah tidak berlaku.
    session.info.pop(CACHE_KEY, None)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _valid_limit(value: Any) -> bool:
    # bool adalah subclass int: ditolak. None (tanpa batas) hanya dari katalog, bukan override.
    return type(value) is int and value >= 0


def apply_overrides(
    base: Entitlements, overrides: Any, non_core_modules: frozenset[str]
) -> Entitlements:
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
                for name in sorted(set(value) - non_core_modules):
                    logger.error("plans: unknown or core module %r ignored", name[:64])
                changes[key] = frozenset(value) & non_core_modules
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

    def __init__(
        self,
        session: AsyncSession,
        *,
        now: Callable[[], datetime] = _utcnow,
        registry: ModuleRegistry | None = None,
    ) -> None:
        if registry is None:
            from app.modules.registry import module_registry  # lokal: core tak bergantung modul

            registry = module_registry
        self._session = session
        self._now = now
        self._non_core_modules = registry.keys() - registry.core_keys()

    async def current(self) -> TenantPlan:
        try:
            tenant_id = require_tenant_id()
        except TenantContextMissing:
            logger.error("plans: no tenant context, entitlements fail closed")
            return FAIL_CLOSED_PLAN
        cached = self._session.info.get(CACHE_KEY)
        # `limits.modules` disaring registry pemanggil → registry lain (test) tak berbagi cache.
        if cached is not None and cached[0] == tenant_id and cached[2] == self._non_core_modules:
            plan: TenantPlan = cached[1]
            return plan
        plan = await self._load(tenant_id)
        self._session.info[CACHE_KEY] = (tenant_id, plan, self._non_core_modules)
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
            limits=apply_overrides(catalog.entitlements, row.overrides, self._non_core_modules),
        )

    async def limit(self, key: str) -> int | None:
        if key not in LIMIT_KEYS:
            raise KeyError(key)
        value: int | None = getattr((await self.current()).limits, key)
        return value

    async def allowed_modules(self) -> frozenset[str]:
        return (await self.current()).limits.modules


async def start_trial(session: AsyncSession) -> bool:
    """Paket default tenant baru (keputusan PO 26 Des 2026): trial lewat `platform_start_trial`.

    Untuk tenant konteks yang belum punya baris saja; paket yang sudah ada tidak pernah ditimpa
    (fungsi SQL `ON CONFLICT DO NOTHING`). Mengembalikan True bila baris trial dibuat. Hanya untuk
    jalur provisioning/signup: baris `tenant_plans` tidak pernah dihapus (runtime hanya SELECT),
    sehingga trial tidak bisa diulang untuk tenant yang sudah pernah punya paket.
    """
    tenant_id = await ensure_tenant_bound(session)  # fungsi SQL mensyaratkan GUC = tenant ini
    created = await session.scalar(START_TRIAL_SQL, {"tenant_id": tenant_id})
    session.info.pop(CACHE_KEY, None)
    return bool(created)
