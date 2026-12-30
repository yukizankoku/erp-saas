"""Endpoint `/api/v1/views` (CORE-UX-01, ADR 0019 §3). Controller tipis.

Hanya milik pemanggil (tanpa parameter user); view user/tenant lain = 404. Cukup keanggotaan
tenant (`require_member`); izin `view` model diperiksa service. Sengaja tanpa
`allow_when_read_only`: paket baca-saja menolak tulis (ADR 0020 §6).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.modules.registry import ModuleRegistry
from app.framework.http_version import IfMatch, set_etag
from app.modules.enablement.controllers import get_module_registry
from app.modules.iam.access import AccessContext, require_member
from app.modules.views.models import SavedView
from app.modules.views.schemas import ViewCreate, ViewList, ViewRead, ViewUpdate
from app.modules.views.service import SavedViewService

# Definisi maksimal 16 KiB; sisanya ruang untuk spasi dan escape JSON.
router = APIRouter(prefix="/views", tags=["views"], max_body_size=64 * 1024)

Member = Annotated[AccessContext, Depends(require_member())]


def get_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    registry: Annotated[ModuleRegistry, Depends(get_module_registry)],
) -> SavedViewService:
    return SavedViewService(session, registry)


Service = Annotated[SavedViewService, Depends(get_service)]


def _out(view: SavedView) -> ViewRead:
    return ViewRead.model_validate(
        {
            "id": view.id,
            "model": view.model_key,
            "name": view.name,
            "definition": view.definition,
            "is_default": view.is_default,
            "version": view.version,
        }
    )


async def _saved(service: SavedViewService, view: SavedView, response: Response) -> ViewRead:
    out = _out(view)
    await service.session.commit()
    set_etag(response, out.version)
    return out


@router.get("", response_model=ViewList)
async def list_views(
    access: Member, service: Service, model: Annotated[str, Query(min_length=1, max_length=64)]
) -> ViewList:
    return ViewList(items=[_out(v) for v in await service.list(access, model)])


@router.post("", response_model=ViewRead, status_code=status.HTTP_201_CREATED)
async def create_view(
    body: ViewCreate, access: Member, service: Service, response: Response
) -> ViewRead:
    return await _saved(service, await service.create(access, body), response)


@router.put("/{view_id}", response_model=ViewRead)
async def update_view(
    view_id: UUID,
    body: ViewUpdate,
    version: IfMatch,
    access: Member,
    service: Service,
    response: Response,
) -> ViewRead:
    view = await service.update(access, view_id, body, expected_version=version)
    return await _saved(service, view, response)


@router.delete("/{view_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_view(view_id: UUID, access: Member, service: Service) -> None:
    await service.delete(access, view_id)
    await service.session.commit()


@router.put("/{view_id}/default", response_model=ViewRead)
async def set_default_view(
    view_id: UUID, access: Member, service: Service, response: Response
) -> ViewRead:
    view = await service.set_default(access, view_id, is_default=True)
    return await _saved(service, view, response)


@router.delete("/{view_id}/default", response_model=ViewRead)
async def unset_default_view(
    view_id: UUID, access: Member, service: Service, response: Response
) -> ViewRead:
    view = await service.set_default(access, view_id, is_default=False)
    return await _saved(service, view, response)
