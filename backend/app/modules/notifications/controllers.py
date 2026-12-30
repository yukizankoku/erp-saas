"""Endpoint `/api/v1/notifications/*` (CORE-NTF-01/02/04). Controller tipis.

Semua rute hanya untuk user yang sedang masuk (`ctx.user_id`): tidak ada parameter user. Notifikasi
milik user lain / tenant lain = 404. Permission `core.notifications.view|edit` (swalayan).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.iam.markers import allow_when_read_only
from app.core.ports.jobs import JobQueue
from app.core.ports.providers import get_job_queue, get_realtime
from app.core.ports.realtime import Realtime
from app.modules.auth.services import is_email_verified
from app.modules.iam.access import AccessContext, require_permission
from app.modules.notifications import jobs as _jobs  # noqa: F401  (daftar job handler & templat)
from app.modules.notifications.events import DEFAULT_LANGUAGE, LANGUAGES, events
from app.modules.notifications.models import Notification
from app.modules.notifications.permissions import NOTIFICATIONS_EDIT, NOTIFICATIONS_VIEW
from app.modules.notifications.schemas import (
    MarkAllReadOut,
    NotificationOut,
    NotificationPage,
    PreferenceOut,
    PreferencesIn,
    PreferencesOut,
    QuietHoursModel,
    UnreadCountOut,
)
from app.modules.notifications.service import NotificationService, PreferenceView, QuietHours

router = APIRouter(prefix="/notifications", tags=["notifications"])

ViewCtx = Annotated[AccessContext, Depends(require_permission(NOTIFICATIONS_VIEW))]
EditCtx = Annotated[AccessContext, Depends(require_permission(NOTIFICATIONS_EDIT))]


def _language(accept_language: str | None) -> str:
    primary = (accept_language or "").split(",")[0].strip().lower()[:2]
    return primary if primary in LANGUAGES else DEFAULT_LANGUAGE


def _lang_dependency(
    accept_language: Annotated[str | None, Header()] = None,
) -> str:
    return _language(accept_language)


Lang = Annotated[str, Depends(_lang_dependency)]


async def get_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    jobs: Annotated[JobQueue, Depends(get_job_queue)],
    realtime: Annotated[Realtime, Depends(get_realtime)],
) -> NotificationService:
    return NotificationService(session, jobs, realtime)


Service = Annotated[NotificationService, Depends(get_service)]


def _out(row: Notification, lang: str) -> NotificationOut:
    title, body = events.render(row.event_type, lang, row.payload)
    return NotificationOut(
        id=row.id,
        event_type=row.event_type,
        title=title,
        body=body,
        payload=row.payload,
        link=row.link,
        read_at=row.read_at,
        created_at=row.created_at,
    )


@router.get("", response_model=NotificationPage)
async def list_notifications(
    ctx: ViewCtx,
    service: Service,
    lang: Lang,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    cursor: UUID | None = None,
    unread_only: bool = False,
) -> NotificationPage:
    rows, next_cursor = await service.list_for_user(
        ctx.user_id, limit=limit, cursor=cursor, unread_only=unread_only
    )
    return NotificationPage(items=[_out(r, lang) for r in rows], next_cursor=next_cursor)


@router.get("/unread-count", response_model=UnreadCountOut)
async def unread_count(ctx: ViewCtx, service: Service) -> UnreadCountOut:
    return UnreadCountOut(count=await service.unread_count(ctx.user_id))


@router.post("/read-all", response_model=MarkAllReadOut)
@allow_when_read_only  # status pribadi pengguna, bukan data bisnis (ADR 0020 §6)
async def mark_all_read(ctx: EditCtx, service: Service) -> MarkAllReadOut:
    updated = await service.mark_all_read(ctx.user_id)
    await service.session.commit()
    return MarkAllReadOut(updated=updated)


@router.post("/{notification_id}/read", response_model=NotificationOut)
@allow_when_read_only  # status pribadi pengguna, bukan data bisnis (ADR 0020 §6)
async def mark_read(
    notification_id: UUID, ctx: EditCtx, service: Service, lang: Lang
) -> NotificationOut:
    row = await service.mark_read(ctx.user_id, notification_id)
    out = _out(row, lang)
    await service.session.commit()
    return out


async def _preferences_out(
    service: NotificationService, user_id: UUID, lang: str
) -> PreferencesOut:
    return PreferencesOut(
        email_verified=await is_email_verified(service.session, user_id),
        items=[
            PreferenceOut(
                event_type=v.event_type,
                title=events.render(v.event_type, lang, {})[0] or v.event_type,
                in_app=v.in_app,
                email=v.email,
            )
            for v in await service.get_preferences(user_id)
        ],
    )


@router.get("/preferences", response_model=PreferencesOut)
async def get_preferences(ctx: ViewCtx, service: Service, lang: Lang) -> PreferencesOut:
    return await _preferences_out(service, ctx.user_id, lang)


@router.put("/preferences", response_model=PreferencesOut)
@allow_when_read_only  # status pribadi pengguna, bukan data bisnis (ADR 0020 §6)
async def put_preferences(
    body: PreferencesIn, ctx: EditCtx, service: Service, lang: Lang
) -> PreferencesOut:
    await service.set_preferences(
        ctx.user_id, [PreferenceView(i.event_type, i.in_app, i.email) for i in body.items]
    )
    result = await _preferences_out(service, ctx.user_id, lang)
    await service.session.commit()
    return result


@router.get("/quiet-hours", response_model=QuietHoursModel)
async def get_quiet_hours(ctx: ViewCtx, service: Service) -> QuietHoursModel:
    q = await service.get_quiet_hours(ctx.user_id)
    return QuietHoursModel(start=q.start, end=q.end, timezone=q.timezone)


@router.put("/quiet-hours", response_model=QuietHoursModel)
@allow_when_read_only  # status pribadi pengguna, bukan data bisnis (ADR 0020 §6)
async def put_quiet_hours(body: QuietHoursModel, ctx: EditCtx, service: Service) -> QuietHoursModel:
    saved = await service.set_quiet_hours(
        ctx.user_id, QuietHours(body.start, body.end, body.timezone)
    )
    await service.session.commit()
    return QuietHoursModel(start=saved.start, end=saved.end, timezone=saved.timezone)
