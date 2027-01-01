"""Endpoint `/api/v1/meta/*`: metadata model (ADR 0019 §2) dan daftar ekspor. Controller tipis.

Cukup keanggotaan tenant (`require_member`); izin `view` entitas + modul aktif diperiksa service
(404 identik). Respons per-user: `Cache-Control: private, no-cache` + ETag lemah.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.iam.markers import allow_when_archived
from app.core.modules.registry import ModuleRegistry
from app.modules.enablement.controllers import get_module_registry
from app.modules.iam.access import AccessContext, require_member
from app.modules.meta.custom_fields import CustomFieldsMetaSource
from app.modules.meta.ports import CustomFieldSource
from app.modules.meta.schemas import ExportSourceRead, ExportSourcesRead, ModelMetaRead
from app.modules.meta.service import MetaService, export_sources

router = APIRouter(prefix="/meta", tags=["meta"])


def get_custom_field_source(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CustomFieldSource:
    """Definisi field kustom efektif (ADR 0014) untuk sesi request ini; di-override test."""
    return CustomFieldsMetaSource(session)


_CACHE_HEADERS = {"Cache-Control": "private, no-cache", "Vary": "Authorization, X-Company-Id"}


@router.get(
    "/models/{model_key}",
    response_model=ModelMetaRead,
    response_model_exclude_none=True,
    responses={304: {"description": "Tidak berubah (If-None-Match cocok)"}},
)
async def get_model_meta(
    model_key: str,
    response: Response,
    access: Annotated[AccessContext, Depends(require_member())],
    session: Annotated[AsyncSession, Depends(get_session)],
    registry: Annotated[ModuleRegistry, Depends(get_module_registry)],
    custom: Annotated[CustomFieldSource, Depends(get_custom_field_source)],
    if_none_match: Annotated[str | None, Header()] = None,
) -> ModelMetaRead | Response:
    result = await MetaService(session, registry, custom).get(access, model_key, if_none_match)
    headers = {**_CACHE_HEADERS, "ETag": result.etag}
    if result.meta is None:
        return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    return ModelMetaRead.model_validate(result.meta)


# `company="none"`: dipakai juga saat arsip, ketika pemilih perusahaan tidak tersedia.
@router.get("/exports", response_model=ExportSourcesRead)
@allow_when_archived  # tenant diarsipkan tetap bisa mengambil datanya (ADR 0020 §6)
async def list_export_sources(
    access: Annotated[AccessContext, Depends(require_member(company="none"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    registry: Annotated[ModuleRegistry, Depends(get_module_registry)],
) -> ExportSourcesRead:
    archived, items = await export_sources(session, registry, access)
    return ExportSourcesRead(
        archived=archived, items=[ExportSourceRead(key=k, base=b) for k, b in items]
    )
