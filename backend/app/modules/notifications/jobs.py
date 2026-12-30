"""Job `notifications.send_email` + templat email outbox `notifications.event` (CORE-NTF-02).

Job dijalankan runner dalam `tenant_context` tenant pemilik job (dijadwalkan `run_at` = akhir jam
tenang bila perlu). Handler memeriksa ULANG preferensi email & keanggotaan saat kirim (preferensi
yang dimatikan selama penundaan = tidak ada email), hanya mengirim ke alamat yang terbukti (#372),
lalu mengantre ke `email_outbox` (port Mailer lewat dispatcher yang sudah ada). Isi email dirender
saat kirim dari `params` yang ditimpa `{}` oleh outbox begitu terkirim.
"""

import logging
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import get_engine
from app.core.email_outbox import enqueue_email, register_template
from app.core.plain_name import plain_name
from app.core.ports.jobs import job_handlers
from app.core.ports.mailer import EmailMessage
from app.core.tenancy.context import require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.modules.iam.services import proven_member_email
from app.modules.notifications.events import events
from app.modules.notifications.repositories import PreferenceRepository
from app.modules.notifications.service import EMAIL_JOB, validate_link

logger = logging.getLogger(__name__)

EMAIL_TEMPLATE = "notifications.event"
EMAIL_TTL = timedelta(hours=24)


def get_notification_sessions() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


def _clean_subject(value: str) -> str:
    """Ganti semua karakter kontrol (CR/LF, tab, NUL, dst.) dengan spasi."""
    return "".join(" " if unicodedata.category(c) == "Cc" else c for c in value)[:200]


def render_notification_email(
    settings: Settings, recipient: str, params: dict[str, Any]
) -> EmailMessage:
    title = str(params["title"])
    body = str(params["body"])
    link = params.get("link")
    text = body
    if link:
        validate_link(str(link))
        text = f"{body}\n\n{settings.web_base_url.rstrip('/')}{link}"
    return EmailMessage(
        to=(recipient,),
        subject=_clean_subject(f"[{settings.app_name}] {title}"),
        text=text,
    )


register_template(EMAIL_TEMPLATE, render_notification_email)


@job_handlers.register(EMAIL_JOB)
async def send_notification_email(payload: dict[str, Any]) -> None:
    tenant_id = require_tenant_id()  # runner menetapkan konteks tenant job
    user_id = UUID(str(payload["user_id"]))
    event = events.find(str(payload["event_type"]))
    if event is None:
        logger.warning("notification email skipped: event type no longer registered")
        return
    async with get_notification_sessions()() as session, session.begin():
        await ensure_tenant_bound(session)
        email = await proven_member_email(session, user_id)
        if email is None:  # bukan member aktif lagi, user nonaktif, atau alamat belum terbukti
            return
        prefs = await PreferenceRepository(session).for_users([user_id], event.key)
        enabled = {p.channel: p.enabled for p in prefs}.get("email", event.default_email)
        if not enabled:
            return
        title, body = events.render(
            event.key, str(payload.get("lang", "id")), payload["payload"], clean=plain_name
        )
        enqueue_email(
            session,
            template=EMAIL_TEMPLATE,
            recipient=email,
            params={"title": title, "body": body, "link": payload.get("link")},
            expires_at=datetime.now(UTC) + EMAIL_TTL,
        )
    logger.info("notification email queued tenant=%s event=%s", tenant_id, event.key)
