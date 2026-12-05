"""Job global modul auth (tanpa tenant): pemangkasan `auth_throttles` kedaluwarsa (#88).

Dipicu endpoint internal terjadwal yang sama dengan dispatch outbox (Bearer secret), lewat
`job_handlers` -- bukan route baru. Tiap batch satu transaksi pendek; total dibatasi `MAX_BATCHES`.
"""

import logging
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.db import get_engine
from app.core.ports.jobs import job_handlers
from app.modules.auth.services import DEFAULT_PRUNE_BATCH, prune_auth_throttles

PRUNE_JOB = "auth.prune_throttles"
MAX_BATCHES = 20

logger = logging.getLogger(__name__)


@job_handlers.register(PRUNE_JOB)
async def prune_throttles_job(payload: dict[str, Any]) -> None:
    batch_size = int(payload.get("batch_size", DEFAULT_PRUNE_BATCH))
    sessions = async_sessionmaker(get_engine(), expire_on_commit=False)
    total = 0
    for _ in range(MAX_BATCHES):
        async with sessions() as session, session.begin():
            deleted = await prune_auth_throttles(session, batch_size=batch_size)
        total += deleted
        if deleted < batch_size:
            break
    logger.info("auth.prune_throttles deleted=%d", total)
