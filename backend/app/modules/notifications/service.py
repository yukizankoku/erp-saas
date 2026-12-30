"""Layanan notifikasi (CORE-NTF-01/02/04, ADR 0017). Tidak commit: transaksi milik pemanggil.

`notify(...)` dipanggil modul domain (event domain) di dalam `tenant_context`:
- in_app aktif  -> baris `notifications` (transaksi pemanggil) + event Realtime per user;
- email aktif   -> job `notifications.send_email` lewat port `JobQueue`; di jam tenang user,
  `run_at` = akhir jam tenang (kecuali jenis event `bypass_quiet_hours`).
Job-lah yang mengantre email ke outbox, hanya untuk alamat yang terbukti (lihat `jobs.py`). Enqueue
job memakai transaksi sendiri (belum outbox transaksional): pemanggil sebaiknya memanggil `notify`
SETELAH commit aksi domain.
"""

import json
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.core.ports.jobs import JobQueue
from app.core.ports.realtime import Realtime, tenant_channel
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordNotFound
from app.modules.iam.services import active_member_ids
from app.modules.notifications.events import EventType, events
from app.modules.notifications.models import (
    CHANNELS,
    Notification,
    NotificationSettings,
)
from app.modules.notifications.quiet_hours import DEFAULT_TIMEZONE, quiet_hours_end
from app.modules.notifications.repositories import (
    NotificationRepository,
    PreferenceRepository,
    SettingsRepository,
    lock_preferences,
)

EMAIL_JOB = "notifications.send_email"
MAX_PAYLOAD_BYTES = 4096
MAX_RECIPIENTS = 1000
MAX_LINK_LENGTH = 500
EMAIL_JOB_ATTEMPTS = 5

Clock = Callable[[], datetime]


class InvalidNotification(ValueError):
    """Argumen `notify` tak valid (kesalahan pemrogram pemanggil, bukan input klien)."""


@dataclass(frozen=True, slots=True)
class QuietHours:
    start: time | None
    end: time | None
    timezone: str


@dataclass(frozen=True, slots=True)
class PreferenceView:
    event_type: str
    in_app: bool
    email: bool


@dataclass(frozen=True, slots=True)
class NotifyResult:
    in_app: tuple[UUID, ...] = ()  # user yang menerima notifikasi in-app
    email: tuple[UUID, ...] = ()  # user yang email-nya di-enqueue
    delayed: tuple[UUID, ...] = ()  # subset `email` yang ditunda ke akhir jam tenang
    skipped: tuple[UUID, ...] = ()  # bukan member aktif tenant


def user_channel(user_id: UUID) -> str:
    """Channel Realtime milik satu user: `t/<tenant>/user/<user>/notifications`."""
    return tenant_channel(f"user/{user_id}/notifications")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def validate_link(link: str | None) -> None:
    if link is None:
        return
    # Hanya path relatif aplikasi (anti open-redirect / tautan phishing di email).
    if not link.startswith("/") or link.startswith("//") or len(link) > MAX_LINK_LENGTH:
        raise InvalidNotification("link must be a relative app path starting with a single '/'")
    if any(c in link for c in "\r\n\\"):
        raise InvalidNotification("link contains forbidden characters")


def _validate_payload(payload: dict[str, Any]) -> None:
    try:
        size = len(json.dumps(payload, ensure_ascii=False))
    except (TypeError, ValueError):
        raise InvalidNotification("payload must be JSON-serializable") from None
    if size > MAX_PAYLOAD_BYTES:
        raise InvalidNotification("payload is too large")


def validate_timezone_name(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"unknown IANA timezone: {value[:64]!r}") from None
    return value


class NotificationService:
    def __init__(
        self,
        session: AsyncSession,
        jobs: JobQueue,
        realtime: Realtime,
        *,
        clock: Clock = _utcnow,
    ) -> None:
        self.session = session
        self._jobs = jobs
        self._realtime = realtime
        self._clock = clock
        self.notifications = NotificationRepository(session)
        self.preferences = PreferenceRepository(session)
        self.settings = SettingsRepository(session)

    # ------------------------------------------------------------------ penerbitan (event domain)
    async def notify(
        self,
        event_type: str,
        recipient_user_ids: Collection[UUID],
        payload: dict[str, Any] | None = None,
        *,
        link: str | None = None,
        lang: str = "id",
        dedupe_key: str | None = None,
    ) -> NotifyResult:
        """Terbitkan notifikasi ke penerima sesuai preferensi masing-masing.

        PERINGATAN: panggil SETELAH commit aksi domain. Email di-enqueue pada transaksi terpisah
        (belum outbox transaksional): bila aksi domain di-rollback, email tetap terkirim.
        Pemanggil yang bisa diulang (mis. handler job) WAJIB memberi `dedupe_key` stabil per
        kejadian, agar ulangan tidak mengirim email kedua ke penerima yang sama.

        Jenis event tak terdaftar -> `UnknownEventType` (deny unknown). Penerima yang bukan member
        aktif tenant konteks dilewati (`skipped`).
        """
        event = events.get(event_type)
        data = dict(payload or {})
        _validate_payload(data)
        validate_link(link)
        recipients = list(dict.fromkeys(recipient_user_ids))
        if len(recipients) > MAX_RECIPIENTS:
            raise InvalidNotification("too many recipients")
        if not recipients:
            return NotifyResult()
        tenant_id = await ensure_tenant_bound(self.session)
        members = await active_member_ids(self.session, recipients)
        targets = [u for u in recipients if u in members]
        skipped = tuple(u for u in recipients if u not in members)
        if not targets:
            return NotifyResult(skipped=skipped)

        prefs = await self._effective_prefs(targets, event)
        settings = await self.settings.for_users(targets)
        now = self._clock()

        created: list[Notification] = []
        emailed: list[UUID] = []
        delayed: list[UUID] = []
        for user_id in targets:
            in_app, email = prefs[user_id]
            if in_app:
                created.append(
                    Notification(
                        user_id=user_id,
                        tenant_id=tenant_id,
                        event_type=event.key,
                        payload=data,
                        link=link,
                    )
                )
            if email:
                run_at = (
                    None if event.bypass_quiet_hours else self._quiet_end(settings, user_id, now)
                )
                await self._jobs.enqueue(
                    EMAIL_JOB,
                    {
                        "user_id": str(user_id),
                        "event_type": event.key,
                        "payload": data,
                        "link": link,
                        "lang": lang,
                    },
                    run_at=run_at,
                    max_attempts=EMAIL_JOB_ATTEMPTS,
                    idempotency_key=(
                        f"ntf-email-{uuid7()}"
                        if dedupe_key is None
                        else f"ntf-email-{event.key}:{dedupe_key}:{user_id}"
                    ),
                )
                emailed.append(user_id)
                if run_at is not None:
                    delayed.append(user_id)
        if created:
            self.session.add_all(created)
            await self.session.flush()
            for row in created:
                await self._publish(row)
        return NotifyResult(
            in_app=tuple(n.user_id for n in created),
            email=tuple(emailed),
            delayed=tuple(delayed),
            skipped=skipped,
        )

    async def _effective_prefs(
        self, user_ids: list[UUID], event: EventType
    ) -> dict[UUID, tuple[bool, bool]]:
        rows = await self.preferences.for_users(user_ids, event.key)
        explicit = {(r.user_id, r.channel): r.enabled for r in rows}
        return {
            u: (
                explicit.get((u, "in_app"), event.default_in_app),
                explicit.get((u, "email"), event.default_email),
            )
            for u in user_ids
        }

    @staticmethod
    def _quiet_end(
        settings: dict[UUID, NotificationSettings], user_id: UUID, now: datetime
    ) -> datetime | None:
        row = settings.get(user_id)
        if row is None:
            return None
        return quiet_hours_end(
            now, row.quiet_start, row.quiet_end, row.timezone or DEFAULT_TIMEZONE
        )

    async def _publish(self, row: Notification) -> None:
        # Polling cukup di fase awal: event hanya memberi tahu klien agar memuat ulang.
        await self._realtime.publish(
            user_channel(row.user_id),
            {"type": "notification.created", "id": str(row.id), "event_type": row.event_type},
        )

    # ------------------------------------------------------------------ baca / tandai dibaca
    async def list_for_user(
        self,
        user_id: UUID,
        *,
        limit: int = 30,
        cursor: UUID | None = None,
        unread_only: bool = False,
    ) -> tuple[list[Notification], UUID | None]:
        rows = await self.notifications.list_owned(
            user_id, limit=limit, cursor=cursor, unread_only=unread_only
        )
        page = rows[:limit]
        next_cursor = page[-1].id if len(rows) > limit and page else None
        return page, next_cursor

    async def unread_count(self, user_id: UUID) -> int:
        return await self.notifications.count_unread(user_id)

    async def mark_read(self, user_id: UUID, notification_id: UUID) -> Notification:
        """Idempoten. Notifikasi milik user lain / tenant lain = `RecordNotFound` (404)."""
        row = await self.notifications.get_owned(user_id, notification_id)
        if row is None:
            raise RecordNotFound()
        if row.read_at is None:
            row.read_at = self._clock()
            await self.session.flush()
        return row

    async def mark_all_read(self, user_id: UUID) -> int:
        return await self.notifications.mark_all_read(user_id)

    # ------------------------------------------------------------------ preferensi & jam tenang
    async def get_preferences(self, user_id: UUID) -> list[PreferenceView]:
        rows = await self.preferences.for_users([user_id])
        explicit = {(r.event_type, r.channel): r.enabled for r in rows}
        views = []
        for key in events.all_keys():
            event = events.get(key)
            views.append(
                PreferenceView(
                    key,
                    explicit.get((key, "in_app"), event.default_in_app),
                    explicit.get((key, "email"), event.default_email),
                )
            )
        return views

    async def set_preferences(self, user_id: UUID, items: Collection[PreferenceView]) -> None:
        """Simpan preferensi (upsert per jenis x kanal). Jenis tak terdaftar -> deny."""
        wanted: dict[tuple[str, str], bool] = {}
        for item in items:
            events.get(item.event_type)
            wanted[(item.event_type, "in_app")] = item.in_app
            wanted[(item.event_type, "email")] = item.email
        assert {c for _, c in wanted} <= set(CHANNELS)
        await lock_preferences(self.session, user_id)
        existing = {
            (r.event_type, r.channel): r for r in await self.preferences.for_users([user_id])
        }
        for (event_type, channel), enabled in wanted.items():
            row = existing.get((event_type, channel))
            if row is None:
                await self.preferences.create(
                    {
                        "user_id": user_id,
                        "event_type": event_type,
                        "channel": channel,
                        "enabled": enabled,
                    }
                )
            elif row.enabled != enabled:
                row.enabled = enabled
        await self.session.flush()

    async def get_quiet_hours(self, user_id: UUID) -> QuietHours:
        row = (await self.settings.for_users([user_id])).get(user_id)
        if row is None:
            return QuietHours(None, None, DEFAULT_TIMEZONE)
        return QuietHours(row.quiet_start, row.quiet_end, row.timezone or DEFAULT_TIMEZONE)

    async def set_quiet_hours(self, user_id: UUID, value: QuietHours) -> QuietHours:
        validate_timezone_name(value.timezone)
        if (value.start is None) != (value.end is None):
            raise ValueError("quiet hours start and end must be set together")
        await lock_preferences(self.session, user_id)
        row = (await self.settings.for_users([user_id])).get(user_id)
        if row is None:
            await self.settings.create(
                {
                    "user_id": user_id,
                    "quiet_start": value.start,
                    "quiet_end": value.end,
                    "timezone": value.timezone,
                }
            )
        else:
            row.quiet_start = value.start
            row.quiet_end = value.end
            row.timezone = value.timezone
        await self.session.flush()
        return value
