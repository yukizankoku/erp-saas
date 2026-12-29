"""Endpoint `/api/v1/recycle-bin` (CORE-REC, ADR 0013 addendum). Controller tipis.

Otorisasi berlapis: route (`core.recycle.*`) lalu per entitas di `RecycleBinService` (izin
view/delete entitas + modul aktif). `{model}` divalidasi allowlist registry recycle (`get_model`):
tak dikenal, tak recyclable, tenant lain, di luar scope, atau tak terhapus → 404 seragam.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.framework.recycle import RecycleBinService
from app.modules.iam.access import AccessContext, require_permission
from app.modules.recycle.permissions import RECYCLE_PURGE, RECYCLE_RESTORE, RECYCLE_VIEW
from app.modules.recycle.schemas import DeletedItem, DeletedPage, RestoredRef, RestoreResult

router = APIRouter(prefix="/recycle-bin", tags=["recycle-bin"])

Session = Annotated[AsyncSession, Depends(get_session)]
View = Annotated[AccessContext, Depends(require_permission(RECYCLE_VIEW))]
Restore = Annotated[AccessContext, Depends(require_permission(RECYCLE_RESTORE))]
Purge = Annotated[AccessContext, Depends(require_permission(RECYCLE_PURGE))]


def _service(session: AsyncSession, access: AccessContext) -> RecycleBinService:
    settings = get_settings()
    return RecycleBinService(
        session,
        permissions=access.permissions,
        retention_days=settings.recycle_retention_days,
        attachment_pending_ttl_seconds=settings.attachment_pending_ttl_seconds,
    )


@router.get("", response_model=DeletedPage)
async def list_deleted(
    access: View,
    session: Session,
    model: Annotated[str | None, Query(max_length=64)] = None,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> DeletedPage:
    """Record terhapus yang boleh dilihat aktor (company aktif + scope data), terbaru dulu."""
    result = await _service(session, access).list_deleted(model, page=page, page_size=page_size)
    return DeletedPage(
        items=[
            DeletedItem(
                model=r.entity_type,
                id=r.id,
                label=r.label,
                deleted_at=r.deleted_at,
                deleted_by=r.deleted_by,
                company_id=r.company_id,
                purge_at=r.purge_at,
            )
            for r in result.items
        ],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
        models=list(result.models),
    )


@router.post("/{model}/{record_id}/restore", response_model=RestoreResult)
async def restore(model: str, record_id: UUID, access: Restore, session: Session) -> RestoreResult:
    outcome = await _service(session, access).restore(model, record_id)
    out = RestoreResult(
        model=outcome.entity_type,
        id=outcome.id,
        restored=[RestoredRef(model=m, id=i) for m, i in outcome.restored],
    )
    await session.commit()
    return out


@router.delete("/{model}/{record_id}", status_code=204)
async def purge(model: str, record_id: UUID, access: Purge, session: Session) -> Response:
    await _service(session, access).purge(model, record_id)
    await session.commit()
    return Response(status_code=204)
