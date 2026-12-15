"""Endpoint internal (bukan untuk klien): dipicu penjadwal (Vercel Cron / GitHub Actions).

`POST /api/internal/email-outbox/dispatch` dilindungi `OUTBOX_DISPATCH_SECRET` (header
`Authorization: Bearer <secret>`), dibandingkan constant-time. Tanpa secret yang valid dikonfigurasi
(kosong atau < 32 karakter) endpoint berpura-pura tidak ada (404). Tidak masuk skema OpenAPI.
"""

import hashlib
import hmac
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.db import get_engine
from app.core.email_outbox import OutboxDispatcher
from app.core.iam.markers import INTERNAL_SECRET, mark
from app.core.ports.jobs import job_handlers
from app.core.ports.mailer import Mailer
from app.core.ports.providers import get_mailer

MIN_SECRET_LENGTH = 32
# Job pemeliharaan global (tanpa tenant) yang ikut dijalankan pemicu terjadwal yang sama.
MAINTENANCE_JOBS = ("auth.prune_throttles",)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal", tags=["internal"], include_in_schema=False)


class DispatchOut(BaseModel):
    claimed: int
    sent: int
    retried: int
    dead: int
    expired: int


def get_outbox_sessions() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def require_dispatch_secret(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    secret = settings.outbox_dispatch_secret
    configured = secret.get_secret_value() if secret else ""
    if len(configured) < MIN_SECRET_LENGTH:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    scheme, _, supplied = (authorization or "").partition(" ")
    # Selalu bandingkan (hash panjang tetap) agar waktu tidak bergantung pada isi/panjang input.
    valid = hmac.compare_digest(_digest(supplied), _digest(configured))
    if scheme.lower() != "bearer" or not valid:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)


mark(require_dispatch_secret, INTERNAL_SECRET)  # penanda akses rute (ADR 0008 §5)


async def run_maintenance_jobs() -> None:
    """Best-effort: kegagalan pemeliharaan tidak boleh menggagalkan dispatch email."""
    for name in MAINTENANCE_JOBS:
        try:
            await job_handlers.get(name)({})
        except Exception:
            logger.exception("maintenance job failed: %s", name)


@router.post(
    "/email-outbox/dispatch",
    response_model=DispatchOut,
    dependencies=[Depends(require_dispatch_secret)],  # dievaluasi sebelum dependency lain
)
async def dispatch_email_outbox(
    settings: Annotated[Settings, Depends(get_settings)],
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(get_outbox_sessions)],
    mailer: Annotated[Mailer, Depends(get_mailer)],
) -> DispatchOut:
    result = await OutboxDispatcher(sessions, mailer, settings).dispatch()
    await run_maintenance_jobs()
    return DispatchOut(
        claimed=result.claimed,
        sent=result.sent,
        retried=result.retried,
        dead=result.dead,
        expired=result.expired,
    )
