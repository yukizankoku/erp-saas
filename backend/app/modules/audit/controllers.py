"""Endpoint `/api/v1/audit/*`: penampil audit read-only (CORE-AUD-02/04, ADR 0010 addendum B).

Controller tipis: izin `core.audit.view` → validasi query → `AuditService`. Batas company
(DataScope + `X-Company-Id`) dan retensi paket (`audit_retention_days`, lewat `EntitlementService`)
diterapkan service. Sengaja tanpa POST/PUT/PATCH/DELETE (append-only).
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.plans.service import EntitlementService
from app.framework.audit.models import ACTIONS
from app.framework.errors import InvalidInput
from app.modules.audit.permissions import AUDIT_VIEW
from app.modules.audit.schemas import AuditEventRead, AuditPageRead
from app.modules.audit.services import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    AuditFilters,
    AuditPage,
    AuditService,
    InvalidCursor,
    as_utc,
    in_date_bounds,
    retention_cutoff,
)
from app.modules.iam.access import AccessContext, require_permission
from app.modules.iam.services import member_display_names

router = APIRouter(prefix="/audit", tags=["audit"])

Session = Annotated[AsyncSession, Depends(get_session)]
Access = Annotated[AccessContext, Depends(require_permission(AUDIT_VIEW))]
# Nama tabel/entitas (kolom `entity_type` String(64)); menolak NUL byte dan karakter aneh.
_ENTITY = r"^[A-Za-z0-9_.]+$"
EntityTypePath = Annotated[str, Path(min_length=1, max_length=64, pattern=_ENTITY)]
EntityTypeQuery = Annotated[str | None, Query(min_length=1, max_length=64, pattern=_ENTITY)]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


async def _page(session: AsyncSession, page: AuditPage) -> AuditPageRead:
    items = [AuditEventRead.model_validate(row) for row in page.items]
    names = await member_display_names(
        session, [i.actor_user_id for i in items if i.actor_user_id is not None]
    )
    for item in items:
        if item.actor_user_id is not None:
            item.actor_name = names.get(item.actor_user_id) or None
    return AuditPageRead(items=items, next_cursor=page.next_cursor)


@router.get("/records/{entity_type}/{entity_id}", response_model=AuditPageRead)
async def record_history(
    entity_type: EntityTypePath,
    entity_id: UUID,
    access: Access,
    session: Session,
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> AuditPageRead:
    try:
        page = await AuditService(session).history(
            entity_type,
            entity_id,
            visible_since=await retention_cutoff(EntitlementService(session)),
            limit=limit,
            cursor=cursor,
            scope=access.scope,
            active_company_id=access.company_id,
        )
    except InvalidCursor:
        raise InvalidInput() from None
    return await _page(session, page)


@router.get("/events", response_model=AuditPageRead)
async def list_events(
    access: Access,
    session: Session,
    actor_user_id: UUID | None = None,
    action: Annotated[list[str] | None, Query()] = None,
    entity_type: EntityTypeQuery = None,
    entity_id: UUID | None = None,
    company_id: UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> AuditPageRead:
    if action:
        if len(action) > len(ACTIONS):
            raise InvalidInput()
        action = sorted(set(action))
        if any(a not in ACTIONS for a in action):
            raise InvalidInput()
    date_from, date_to = as_utc(date_from), as_utc(date_to)  # naif = UTC
    if any(d is not None and not in_date_bounds(d) for d in (date_from, date_to)):
        raise InvalidInput()
    if date_from is not None and date_to is not None and date_from >= date_to:
        raise InvalidInput()
    filters = AuditFilters(
        actor_user_id=actor_user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        company_id=company_id,
        date_from=date_from,
        date_to=date_to,
    )
    try:
        page = await AuditService(session).search(
            filters,
            visible_since=await retention_cutoff(EntitlementService(session)),
            limit=limit,
            cursor=cursor,
            scope=access.scope,
            active_company_id=access.company_id,
        )
    except InvalidCursor:
        raise InvalidInput() from None
    return await _page(session, page)
