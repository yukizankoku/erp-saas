"""Pengajuan persetujuan dari modul pemilik dokumen (ADR 0018 §8, ADR 0021 §8).

Endpoint pengajuan milik modul dokumen: izin `edit`-nya sendiri, lalu `submit_record`, lalu
`commit_and_notify`. Notifikasi baru dikirim setelah commit (ADR 0017) dan kegagalannya tidak
membatalkan pengajuan.
"""

import logging
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.ports.jobs import JobQueue
from app.core.ports.providers import get_job_queue, get_realtime
from app.core.ports.realtime import Realtime
from app.framework.resource import ResourceService
from app.modules.approval.service import ApprovalOutcome, ApprovalService
from app.modules.notifications.service import NotificationService

logger = logging.getLogger(__name__)


async def get_approval_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    jobs: Annotated[JobQueue, Depends(get_job_queue)],
    realtime: Annotated[Realtime, Depends(get_realtime)],
) -> ApprovalService:
    return ApprovalService(session, NotificationService(session, jobs, realtime))


Approvals = Annotated[ApprovalService, Depends(get_approval_service)]


async def submit_record(
    records: ResourceService[Any, Any, Any],
    approvals: ApprovalService,
    record_id: UUID,
    *,
    expected_version: int,
) -> ApprovalOutcome:
    """Ajukan persis versi yang dilihat pengaju; tidak commit."""
    await records.prepare_submit(record_id, expected_version=expected_version)
    return await approvals.submit(records.model_key, record_id)


async def commit_and_notify(approvals: ApprovalService, outcome: ApprovalOutcome) -> None:
    session = approvals.session
    await session.commit()
    try:
        await approvals.dispatch(outcome)
        await session.commit()
    except Exception:
        await session.rollback()
        logger.exception("approval notification dispatch failed")
