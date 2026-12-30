"""Job `plans.trial_reminder`: pengingat H-3/H-1 akhir trial (ADR 0020 §7, ADR 0017).

Diantre `lifecycle.py` dan dijalankan runner dalam `tenant_context` tenant (role aplikasi). Penerima
= member yang boleh membuka halaman paket (Owner, Admin, dan role lain ber-`core.plan.view`).
"""

import math
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import get_engine
from app.core.plans.service import EntitlementService
from app.core.ports.jobs import job_handlers
from app.core.ports.providers import get_job_queue, get_realtime
from app.core.tenancy.session import ensure_tenant_bound
from app.modules.iam.services import members_with_permission
from app.modules.notifications.events import EventType, events
from app.modules.notifications.service import MAX_RECIPIENTS, NotificationService
from app.modules.plans.lifecycle import REMINDER_JOB, reminder_day
from app.modules.plans.permissions import PLAN_VIEW

TRIAL_ENDING = "plan.trial_ending"
PLAN_ROUTE = "/settings/plan"

events.register(
    EventType(
        key=TRIAL_ENDING,
        title={"id": "Masa trial segera berakhir", "en": "Your trial is ending soon"},
        body={
            "id": "Trial berakhir dalam {days} hari. Setelah itu data hanya bisa dilihat.",
            "en": "The trial ends in {days} day(s). After that, data is view-only.",
        },
        default_in_app=True,
        default_email=True,
        from_platform=True,
    )
)


def get_plan_sessions() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


@job_handlers.register(REMINDER_JOB)
async def send_trial_reminder(payload: dict[str, Any]) -> None:
    async with get_plan_sessions()() as session, session.begin():
        await ensure_tenant_bound(session)
        plan = await EntitlementService(session).current()
        ends = plan.trial_ends_at
        # Sudah upgrade, diperpanjang, atau habis sejak diantre → pengingat ini basi.
        if plan.status != "trial" or ends is None:
            return
        deadline, day = str(payload["trial_ends_at"]), int(payload["day"])
        now = datetime.now(UTC)
        # H-3 yang baru jalan saat sudah H-1 dilewati: pengingat H-1 punya job sendiri.
        if ends != datetime.fromisoformat(deadline) or reminder_day(ends, now) != day:
            return
        recipients = sorted(await members_with_permission(session, PLAN_VIEW))[:MAX_RECIPIENTS]
        days = math.ceil((ends - now).total_seconds() / 86400)
        await NotificationService(session, get_job_queue(), get_realtime()).notify(
            TRIAL_ENDING,
            recipients,
            {"days": days},
            link=PLAN_ROUTE,
            dedupe_key=f"{deadline}:{day}",
        )
