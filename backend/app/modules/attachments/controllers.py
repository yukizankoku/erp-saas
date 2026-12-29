"""Endpoint `/api/v1/attachments/*` (CORE-ATT-01..04). Controller tipis.

Izin dua lapis (ADR 0009 addendum): `core.attachments.view` (daftar, unduh) /
`core.attachments.create` (minta upload, confirm) lewat `require_permission`, lalu checker induk
(`ParentAccessRegistry`) mensyaratkan permission modul induk dan `DataScope`.
`require_permission` menetapkan konteks tenant+user dan sesi transaksi yang sama.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.ports.providers import get_storage
from app.core.ports.storage import ObjectStorage
from app.framework.attachments.access import ParentAccessRegistry, parent_access
from app.framework.attachments.schemas import (
    AttachmentOut,
    DownloadResponse,
    UploadRequest,
    UploadResponse,
    UploadTarget,
)
from app.framework.attachments.service import AttachmentService
from app.modules.attachments.permissions import ATTACHMENTS_CREATE, ATTACHMENTS_VIEW
from app.modules.iam.access import AccessContext, require_permission
from app.modules.iam.services import member_display_names

router = APIRouter(prefix="/attachments", tags=["attachments"])


def get_parent_access() -> ParentAccessRegistry:
    return parent_access


def _service_for(code: str) -> Callable[..., Awaitable[AttachmentService]]:
    """Dependency service dengan permission lampiran `code` (lapis 1; lapis 2 = checker induk)."""

    async def dependency(
        access: Annotated[AccessContext, Depends(require_permission(code, company="optional"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        storage: Annotated[ObjectStorage, Depends(get_storage)],
        settings: Annotated[Settings, Depends(get_settings)],
        registry: Annotated[ParentAccessRegistry, Depends(get_parent_access)],
    ) -> AttachmentService:
        return AttachmentService(session, storage, settings, access, registry)

    return dependency


ReadService = Annotated[AttachmentService, Depends(_service_for(ATTACHMENTS_VIEW))]
WriteService = Annotated[AttachmentService, Depends(_service_for(ATTACHMENTS_CREATE))]


@router.post("/uploads", response_model=UploadResponse, status_code=status.HTTP_201_CREATED)
async def request_upload(body: UploadRequest, service: WriteService) -> UploadResponse:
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
async def confirm_upload(attachment_id: UUID, service: WriteService) -> AttachmentOut:
    attachment = await service.confirm_upload(attachment_id)
    await service.session.commit()
    return AttachmentOut.model_validate(attachment)


@router.delete("/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_attachment(attachment_id: UUID, service: WriteService) -> None:
    """Syaratnya sama dengan mengunggah ke data itu: yang boleh mengisi boleh mengosongkan."""
    await service.delete(attachment_id)
    await service.session.commit()


@router.get("", response_model=list[AttachmentOut])
async def list_attachments(
    service: ReadService,
    parent_model: Annotated[str, Query(min_length=1, max_length=64)],
    parent_id: UUID,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AttachmentOut]:
    result = await service.list_for_parent(parent_model, parent_id, page=page, page_size=page_size)
    items = [AttachmentOut.model_validate(a) for a in result.items]
    names = await member_display_names(service.session, [a.uploaded_by for a in items])
    for item in items:
        item.uploaded_by_name = names.get(item.uploaded_by) or None
    return items


@router.get("/{attachment_id}/download-url", response_model=DownloadResponse)
async def download_url(attachment_id: UUID, service: ReadService) -> DownloadResponse:
    link = await service.download_url(attachment_id)
    return DownloadResponse(
        url=link.url.url, expires_at=link.url.expires_at, filename=link.filename
    )
