"""Endpoint `/api/v1/attachments/*` (CORE-ATT-01..04). Controller tipis.

`get_tenant_scope` WAJIB menetapkan konteks tenant+user (setelah autentikasi) dan sesi transaksi
yang sama; implementasi bawaan menolak semua request (fail-closed).
TODO(#64, P1-05): ganti dengan dependency auth (`get_current_principal` → keanggotaan tenant) +
`require_permission`; sampai itu ada, endpoint tidak dapat dipakai di produksi.
"""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.ports.providers import get_storage
from app.core.ports.storage import ObjectStorage
from app.framework.attachments.access import ParentAccessRegistry, parent_access
from app.framework.attachments.errors import ParentForbidden
from app.framework.attachments.schemas import (
    AttachmentOut,
    DownloadResponse,
    UploadRequest,
    UploadResponse,
    UploadTarget,
)
from app.framework.attachments.service import AttachmentService

router = APIRouter(prefix="/attachments", tags=["attachments"])


async def get_tenant_scope() -> AsyncIterator[None]:
    """Dependency `async def` pembuka `tenant_context(...)`; default: ditolak (deny-by-default)."""
    raise ParentForbidden()
    yield  # pragma: no cover


def get_parent_access() -> ParentAccessRegistry:
    return parent_access


async def get_attachment_service(
    _scope: Annotated[None, Depends(get_tenant_scope)],
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: Annotated[ObjectStorage, Depends(get_storage)],
    settings: Annotated[Settings, Depends(get_settings)],
    registry: Annotated[ParentAccessRegistry, Depends(get_parent_access)],
) -> AttachmentService:
    return AttachmentService(session, storage, settings, registry)


Service = Annotated[AttachmentService, Depends(get_attachment_service)]


@router.post("/uploads", response_model=UploadResponse, status_code=status.HTTP_201_CREATED)
async def request_upload(body: UploadRequest, service: Service) -> UploadResponse:
    ticket = await service.request_upload(
        body.parent_model, body.parent_id, body.filename, body.size_bytes
    )
    await service.session.commit()
    up = ticket.upload
    return UploadResponse(
        attachment=AttachmentOut.model_validate(ticket.attachment),
        upload=UploadTarget(
            url=up.url, method=up.method, headers=up.headers, expires_at=up.expires_at
        ),
    )


@router.post("/{attachment_id}/confirm", response_model=AttachmentOut)
async def confirm_upload(attachment_id: UUID, service: Service) -> AttachmentOut:
    attachment = await service.confirm_upload(attachment_id)
    await service.session.commit()
    return AttachmentOut.model_validate(attachment)


@router.get("", response_model=list[AttachmentOut])
async def list_attachments(
    service: Service,
    parent_model: Annotated[str, Query(min_length=1, max_length=64)],
    parent_id: UUID,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AttachmentOut]:
    result = await service.list_for_parent(parent_model, parent_id, page=page, page_size=page_size)
    return [AttachmentOut.model_validate(a) for a in result.items]


@router.get("/{attachment_id}/download-url", response_model=DownloadResponse)
async def download_url(attachment_id: UUID, service: Service) -> DownloadResponse:
    link = await service.download_url(attachment_id)
    return DownloadResponse(
        url=link.url.url, expires_at=link.url.expires_at, filename=link.filename
    )
