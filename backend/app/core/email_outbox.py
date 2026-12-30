"""Outbox email global (CORE-IAM-02, #59; ADR 0006 §6).

Tabel `email_outbox` GLOBAL (tanpa tenant_id/RLS) diisi dalam transaksi yang sama dengan aksinya
(`enqueue_email` hanya `session.add`, tanpa commit): rollback aksi = tidak ada email. Pengiriman
dilakukan terpisah oleh `OutboxDispatcher` (dipicu endpoint internal terjadwal), sehingga waktu
respons endpoint tidak bergantung pada penyedia email.

Keputusan penyimpanan token: yang disimpan adalah NAMA template + PARAMETER (`params`, JSONB; memuat
token reset), bukan isi email. Template dirender saat kirim. `params` ditimpa `{}` begitu baris
berstatus `sent`/`dead` (terkirim, gagal permanen, atau kedaluwarsa), sehingga token tidak tersimpan
polos lebih lama dari perlu. `last_error` selalu lewat `redact_error` (tanpa token/alamat).

Status: pending -> sending (lease `locked_until`) -> sent | pending (retry, backoff) | dead.
Klaim memakai `FOR UPDATE SKIP LOCKED` sehingga dispatcher paralel tidak mengirim ganda; lease yang
habis (worker mati) dapat diklaim ulang. Kunci idempotensi penyedia = id baris.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Uuid,
    func,
    or_,
    select,
    text,
)
from sqlalchemy import update as sa_update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from app.core.adapters.pg_jobs import MAX_ERROR_LENGTH, redact_error
from app.core.config import Settings
from app.core.db import Base
from app.core.ids import uuid7
from app.core.ports.mailer import EmailMessage, MailDeliveryError, Mailer

logger = logging.getLogger(__name__)

PENDING, SENDING, SENT, DEAD = "pending", "sending", "sent", "dead"
STATUSES = ("pending", "sending", "sent", "failed", "dead")  # "failed" cadangan (tak dipakai kini)
_EMPTY: dict[str, Any] = {}


class EmailOutbox(Base):
    __tablename__ = "email_outbox"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'sending', 'sent', 'failed', 'dead')", name="status"
        ),
        CheckConstraint("attempts >= 0", name="attempts"),
        Index("ix_email_outbox_status_next_attempt_at", "status", "next_attempt_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    template: Mapped[str] = mapped_column(String(64))
    recipient: Mapped[str] = mapped_column(String(254))
    # Memuat token reset SEMENTARA; ditimpa {} setelah sent/dead.
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(MAX_ERROR_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# ----------------------------------------------------------------------------- template registry

TemplateRenderer = Callable[[Settings, str, dict[str, Any]], EmailMessage]
_templates: dict[str, TemplateRenderer] = {}
_yielding: set[str] = set()


class TemplateError(RuntimeError):
    """Template tak dikenal / parameter tidak lengkap: permanen (tidak di-retry)."""


def register_template(name: str, renderer: TemplateRenderer, *, yields: bool = False) -> None:
    """`yields`: email yang bisa dipicu siapa saja (pendaftaran, undangan, atau notifikasi dari
    tenant Trial), dikirim setelah semua email lain supaya banjirnya tidak menahan email reset
    kata sandi."""
    _templates[name] = renderer
    if yields:
        _yielding.add(name)


def render_template(
    settings: Settings, template: str, recipient: str, params: dict[str, Any]
) -> EmailMessage:
    renderer = _templates.get(template)
    if renderer is None:
        raise TemplateError("unknown email template")
    try:
        return renderer(settings, recipient, params)
    except (KeyError, TypeError, ValueError) as exc:
        raise TemplateError(f"invalid template parameters ({type(exc).__name__})") from None


def enqueue_email(
    session: AsyncSession,
    *,
    template: str,
    recipient: str,
    params: dict[str, Any],
    expires_at: datetime,
) -> EmailOutbox:
    """Antre email di transaksi pemanggil (TANPA commit): ikut commit/rollback aksinya."""
    row = EmailOutbox(
        template=template,
        recipient=recipient,
        params=params,
        status=PENDING,
        attempts=0,
        expires_at=expires_at,
    )
    session.add(row)
    return row


# ----------------------------------------------------------------------------- dispatcher


def backoff_seconds(attempts: int) -> int:
    """60 dtk, 2, 4, 8 ... menit, maksimum 1 jam."""
    return min(60 * (1 << max(attempts - 1, 0)), 3600)


@dataclass(frozen=True, slots=True)
class DispatchResult:
    claimed: int = 0
    sent: int = 0
    retried: int = 0
    dead: int = 0
    expired: int = 0


class UnexpectedMailError(RuntimeError):
    """Pembungkus exception tak dikenal: hanya nama kelas yang disimpan (pesan bisa memuat PII)."""


@dataclass(frozen=True, slots=True)
class _Claimed:
    lease_until: datetime
    id: UUID
    template: str
    recipient: str
    params: dict[str, Any]
    attempts: int


def _utcnow() -> datetime:
    return datetime.now(UTC)


class OutboxDispatcher:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        mailer: Mailer,
        settings: Settings,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._factory = session_factory
        self._mailer = mailer
        self._settings = settings
        self._clock = clock

    async def dispatch(self, limit: int | None = None) -> DispatchResult:
        expired = await self._expire_and_scrub()
        claimed, dead_on_claim = await self._claim(limit or self._settings.outbox_batch_size)
        sent = retried = 0
        dead = dead_on_claim
        for item in claimed:
            outcome = await self._deliver(item)
            if outcome == SENT:
                sent += 1
            elif outcome == DEAD:
                dead += 1
            else:
                retried += 1
        return DispatchResult(len(claimed), sent, retried, dead, expired)

    async def _expire_and_scrub(self) -> int:
        """Kedaluwarsa -> dead; params baris selesai (sent/dead) dipastikan kosong."""
        now = self._clock()
        async with self._factory() as session, session.begin():
            expired = await session.execute(
                sa_update(EmailOutbox)
                .where(
                    EmailOutbox.expires_at <= now,
                    or_(
                        EmailOutbox.status == PENDING,
                        (EmailOutbox.status == SENDING) & (EmailOutbox.locked_until < now),
                    ),
                )
                .values(
                    status=DEAD,
                    params=_EMPTY,
                    locked_until=None,
                    last_error="Expired: not delivered before expiry",
                )
            )
            await session.execute(
                sa_update(EmailOutbox)
                .where(
                    EmailOutbox.status.in_((SENT, DEAD)),
                    EmailOutbox.params != _EMPTY,
                )
                .values(params=_EMPTY)
            )
            # Masa simpan penerima: baris selesai yang lebih tua dari N hari -> `a***@domain`.
            cutoff = now - timedelta(days=self._settings.outbox_recipient_retention_days)
            await session.execute(
                sa_update(EmailOutbox)
                .where(
                    EmailOutbox.status.in_((SENT, DEAD)),
                    EmailOutbox.created_at < cutoff,
                    EmailOutbox.recipient.not_like("%***@%"),
                )
                .values(
                    recipient=func.left(EmailOutbox.recipient, 1)
                    + "***@"
                    + func.split_part(EmailOutbox.recipient, "@", 2)
                )
            )
        return int(getattr(expired, "rowcount", 0) or 0)

    async def _claim(self, limit: int) -> tuple[list[_Claimed], int]:
        now = self._clock()
        lease = timedelta(seconds=self._settings.outbox_lease_seconds)
        max_attempts = self._settings.outbox_max_attempts
        claimed: list[_Claimed] = []
        dead = 0
        async with self._factory() as session, session.begin():
            stmt = (
                select(EmailOutbox)
                .where(
                    or_(
                        (EmailOutbox.status == PENDING) & (EmailOutbox.next_attempt_at <= now),
                        (EmailOutbox.status == SENDING) & (EmailOutbox.locked_until < now),
                    ),
                    EmailOutbox.expires_at > now,
                )
                .order_by(EmailOutbox.template.in_(sorted(_yielding)), EmailOutbox.next_attempt_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            for row in (await session.execute(stmt)).scalars():
                if row.attempts >= max_attempts:  # lease habis di percobaan terakhir
                    row.status = DEAD
                    row.params = _EMPTY
                    row.locked_until = None
                    row.last_error = "LeaseExpired: worker did not finish the last attempt"
                    dead += 1
                    continue
                row.status = SENDING
                row.attempts += 1
                row.locked_until = now + lease
                claimed.append(
                    _Claimed(
                        now + lease,
                        row.id,
                        row.template,
                        row.recipient,
                        dict(row.params),
                        row.attempts,
                    )
                )
        return claimed, dead

    async def _deliver(self, item: _Claimed) -> str:
        error: BaseException | None = None
        retryable = True
        if self._clock() >= item.lease_until:
            return PENDING  # lease habis (batch lambat): lewati, baris diklaim ulang setelah lease
        try:
            message = render_template(self._settings, item.template, item.recipient, item.params)
            message = EmailMessage(
                to=message.to,
                subject=message.subject,
                text=message.text,
                html=message.html,
                reply_to=message.reply_to,
                idempotency_key=f"email-outbox-{item.id}",
            )
            await self._mailer.send(message)
        except TemplateError as exc:
            error, retryable = exc, False
        except MailDeliveryError as exc:
            error, retryable = exc, exc.retryable
        except Exception as exc:  # dicatat teredaksi di baris, bukan ditelan
            error = UnexpectedMailError(type(exc).__name__)
        return await self._finish(item, error, retryable)

    async def _finish(self, item: _Claimed, error: BaseException | None, retryable: bool) -> str:
        now = self._clock()
        async with self._factory() as session, session.begin():
            row = (
                await session.execute(
                    select(EmailOutbox)
                    .where(
                        EmailOutbox.id == item.id,
                        EmailOutbox.status == SENDING,
                        EmailOutbox.attempts
                        == item.attempts,  # lease diklaim ulang -> jangan timpa
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                return PENDING
            row.locked_until = None
            if error is None:
                row.status = SENT
                row.sent_at = now
                row.params = _EMPTY
                row.last_error = None
                return SENT
            row.last_error = redact_error(error)
            if not retryable or item.attempts >= self._settings.outbox_max_attempts:
                row.status = DEAD
                row.params = _EMPTY
                logger.warning("email outbox row %s is dead", row.id)
                return DEAD
            row.status = PENDING
            row.next_attempt_at = now + timedelta(seconds=backoff_seconds(item.attempts))
            return PENDING
