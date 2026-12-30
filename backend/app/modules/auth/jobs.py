"""Job global modul auth (tanpa tenant): pemangkasan `auth_throttles` kedaluwarsa (#88) dan
pendaftaran yang tidak diselesaikan (#26).

Dipicu endpoint internal terjadwal yang sama dengan dispatch outbox (Bearer secret), lewat
`job_handlers` -- bukan route baru. Berjalan sebagai role aplikasi (`app_runtime`, punya DELETE).
Biaya dibatasi: paling sering sekali per `MIN_INTERVAL_SECONDS` per proses, satu pemangkas
sekaligus lintas instance (`pg_try_advisory_xact_lock`), `statement_timeout` per batch, dan
maksimum `MAX_BATCHES` batch (satu transaksi pendek per batch).
"""

import logging
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import get_engine
from app.core.ports.jobs import job_handlers
from app.modules.auth.services import (
    DEFAULT_PRUNE_BATCH,
    prune_auth_throttles,
    prune_expired_signups,
)

PRUNE_JOB = "auth.prune_throttles"
MAX_BATCHES = 20
MIN_INTERVAL_SECONDS = 15 * 60
STATEMENT_TIMEOUT = "5s"
ADVISORY_LOCK_KEY = 0x45524D88  # kunci unik pemangkas auth_throttles

logger = logging.getLogger(__name__)
_last_run: float | None = None  # waktu monotonic eksekusi terakhir (per proses)


def get_prune_sessions() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


@job_handlers.register(PRUNE_JOB)
async def prune_throttles_job(payload: dict[str, Any]) -> None:
    global _last_run
    now = time.monotonic()
    if _last_run is not None and now - _last_run < MIN_INTERVAL_SECONDS:
        return
    _last_run = now
    batch_size = int(payload.get("batch_size", DEFAULT_PRUNE_BATCH))
    sessions = get_prune_sessions()
    total = 0
    for _ in range(MAX_BATCHES):
        async with sessions() as session, session.begin():
            await session.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
            locked = await session.scalar(
                text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": ADVISORY_LOCK_KEY}
            )
            if not locked:  # pemangkas lain sedang berjalan
                return
            deleted = await prune_auth_throttles(session, batch_size=batch_size)
            await prune_expired_signups(session, batch_size=batch_size)
        total += deleted
        if deleted < batch_size:
            break
    logger.info("auth.prune_throttles deleted=%d", total)
