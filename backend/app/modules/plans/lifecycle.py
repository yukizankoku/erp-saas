"""Siklus hidup paket (ADR 0020 §7, PRD §12): trial habis → `read_only` → 30 hari → `archived`.

Dijalankan role owner/platform lewat `scripts/plan.py lifecycle`. Aman diulang dan diparalelkan:
tiap transisi satu transaksi ber-kunci per tenant dan ter-audit (`plan_change`,
`platform:lifecycle`), tiap pengingat satu job ber-kunci idempotensi.

- Mode baca-saja sudah berlaku sejak `trial_ends_at` (status efektif); job hanya menyimpannya.
- 30 hari dihitung sejak `read_only` tersimpan: run yang terlambat tidak memperpendeknya.
- Hanya paket `trial` yang diarsipkan otomatis: `read_only` pada paket lain keputusan operator.
- Tidak pernah menjadwalkan purge: `purge_pending` dan `purge_after` diisi manual (Keputusan PO 6).
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.plans.models import TenantPlanAssignment
from app.core.ports.jobs import JobQueue
from app.core.tenancy.context import tenant_context
from app.modules.plans.admin import Change, PlanAdminError, PlanState, advance

logger = logging.getLogger(__name__)

OPERATOR = "lifecycle"
ARCHIVE_AFTER = timedelta(days=30)
REMINDER_DAYS = (1, 3)  # terkecil dulu: H-1 menggantikan H-3 yang terlewat
REMINDER_JOB = "plans.trial_reminder"


@dataclass(slots=True)
class LifecycleResult:
    changes: list[Change] = field(default_factory=list)
    reminders: list[tuple[UUID, int]] = field(default_factory=list)  # (tenant, H-n)
    failed: list[UUID] = field(default_factory=list)


async def run_lifecycle(
    factory: async_sessionmaker[AsyncSession],
    queue: JobQueue,
    *,
    apply: bool = False,
    now: datetime | None = None,
) -> LifecycleResult:
    """Majukan semua tenant yang jatuh tempo; galat satu tenant tidak menghentikan yang lain."""
    async with factory() as session:
        # Jam database, bukan jam host CLI: host yang jamnya maju akan mengunci trial lebih awal.
        now = now or (await session.execute(sa.select(sa.func.now()))).scalar_one()
        rows = (await session.execute(_due(now))).all()
    result = LifecycleResult()
    for tenant_id, status, ends, version in rows:
        try:
            if status == "trial" and ends is not None and ends > now:
                if (days := reminder_day(ends, now)) is None:
                    continue
                if apply:
                    await _enqueue_reminder(queue, tenant_id, ends, days)
                result.reminders.append((tenant_id, days))
                continue
            change = await advance(
                factory,
                tenant_id,
                operator=OPERATOR,
                next_status=partial(_next_status, now=now),
                expected_version=version,
                apply=apply,
            )
            if change.changed:
                result.changes.append(change)
        except Exception as exc:
            # Pesan driver bisa memuat rincian koneksi owner: hanya kelasnya yang dicatat.
            reason = str(exc) if isinstance(exc, PlanAdminError) else type(exc).__name__
            logger.error("plan lifecycle failed for %s (%s)", tenant_id, reason)
            result.failed.append(tenant_id)
    return result


def reminder_day(ends: datetime, now: datetime) -> int | None:
    """Pengingat yang berlaku saat ini (H-n terkecil yang sudah tercapai)."""
    return next((n for n in REMINDER_DAYS if ends - now <= timedelta(days=n)), None)


def _next_status(state: PlanState, *, now: datetime) -> str | None:
    """Dicek ulang di bawah kunci; lama `read_only` sudah dijamin `version` yang sama."""
    if state.status == "trial" and state.trial_ends_at is not None and state.trial_ends_at <= now:
        return "read_only"
    if state.status == "read_only" and state.plan_code == "trial":
        return "archived"
    return None


def _due(now: datetime) -> sa.Select[UUID, str, datetime | None, int]:
    plan = TenantPlanAssignment
    return (
        sa.select(plan.tenant_id, plan.status, plan.trial_ends_at, plan.version)
        .where(
            sa.or_(
                sa.and_(
                    plan.status == "trial",
                    plan.trial_ends_at <= now + timedelta(days=max(REMINDER_DAYS)),
                ),
                sa.and_(
                    plan.status == "read_only",
                    plan.plan_code == "trial",
                    plan.status_changed_at <= now - ARCHIVE_AFTER,
                ),
            )
        )
        .order_by(plan.tenant_id)
    )


async def _enqueue_reminder(queue: JobQueue, tenant_id: UUID, ends: datetime, days: int) -> None:
    deadline = ends.astimezone(UTC).isoformat()
    with tenant_context(tenant_id):
        await queue.enqueue(
            REMINDER_JOB,
            {"trial_ends_at": deadline, "day": days},
            # Sekali per tenggat: trial yang diperpanjang mendapat pengingat baru.
            idempotency_key=f"{deadline}:{days}",
        )
