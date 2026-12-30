"""Endpoint `/api/v1/fields/*`: definisi field kustom (CORE-DYN-01, ADR 0014 §14).

Definisi untuk semua perusahaan butuh scope tenant penuh; definisi satu perusahaan butuh scope
penuh perusahaan itu. Key, tipe, jenis data, dan perusahaan tidak bisa diubah setelah dibuat.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.framework.custom_fields.service import DefinitionCreate, DefinitionUpdate
from app.framework.http_version import IfMatch, set_etag
from app.modules.fields.permissions import FIELDS_CONFIGURE, FIELDS_VIEW
from app.modules.fields.schemas import (
    DefinitionPage,
    DefinitionRead,
    DefinitionUsage,
    FieldModelList,
    FieldModelRead,
)
from app.modules.fields.services import FieldDefinitionService
from app.modules.iam.access import AccessContext, require_permission

router = APIRouter(prefix="/fields", tags=["fields"])

Session = Annotated[AsyncSession, Depends(get_session)]
PageNo = Annotated[int, Query(ge=1, le=10_000)]
PageSize = Annotated[int, Query(ge=1, le=200)]
ModelKey = Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,31}\.[a-z][a-z0-9_]{0,31}$")]
View = Annotated[AccessContext, Depends(require_permission(FIELDS_VIEW))]
Configure = Annotated[AccessContext, Depends(require_permission(FIELDS_CONFIGURE))]


@router.get("/models", response_model=FieldModelList)
async def list_models(access: View, session: Session) -> FieldModelList:
    service = FieldDefinitionService(session, access)
    models = await service.models()
    items = [FieldModelRead(key=k, has_company=m.has_company) for k, m in models.items()]
    company = access.company_id
    return FieldModelList(
        items=items,
        can_create_shared=service.can_create(None),
        can_create_company=company is not None and service.can_create(company),
    )


@router.get("/definitions", response_model=DefinitionPage)
async def list_definitions(
    access: View,
    session: Session,
    page: PageNo = 1,
    page_size: PageSize = 50,
    model_key: ModelKey = None,
    company_id: UUID | None = None,
    active: bool | None = None,
) -> DefinitionPage:
    service = FieldDefinitionService(session, access)
    found = await service.search(
        model_key=model_key, company_id=company_id, active=active, page=page, page_size=page_size
    )
    return DefinitionPage(
        items=[service.read(row) for row in found.items],
        page=found.page,
        page_size=found.page_size,
        has_more=found.has_more,
    )


@router.post("/definitions", response_model=DefinitionRead, status_code=status.HTTP_201_CREATED)
async def create_definition(
    body: DefinitionCreate, access: Configure, session: Session, response: Response
) -> DefinitionRead:
    service = FieldDefinitionService(session, access)
    out = service.read(await service.create(body))
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/definitions/{definition_id}", response_model=DefinitionRead)
async def get_definition(
    definition_id: UUID, access: View, session: Session, response: Response
) -> DefinitionRead:
    service = FieldDefinitionService(session, access)
    out = service.read(await service.get(definition_id))
    set_etag(response, out.version)
    return out


@router.get("/definitions/{definition_id}/usage", response_model=DefinitionUsage)
async def get_usage(definition_id: UUID, access: Configure, session: Session) -> DefinitionUsage:
    """Pemakaian field ini: untuk peringatan sebelum menghapusnya dan sesudah membatasinya."""
    return await FieldDefinitionService(session, access).usage(definition_id)


@router.patch("/definitions/{definition_id}", response_model=DefinitionRead)
async def update_definition(
    definition_id: UUID,
    body: DefinitionUpdate,
    access: Configure,
    version: IfMatch,
    session: Session,
    response: Response,
) -> DefinitionRead:
    service = FieldDefinitionService(session, access)
    out = service.read(await service.update(definition_id, body, expected_version=version))
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/definitions/{definition_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_definition(
    definition_id: UUID, access: Configure, version: IfMatch, session: Session
) -> None:
    """Nilainya tetap tersimpan; key yang sama dengan tipe yang sama memunculkannya lagi."""
    await FieldDefinitionService(session, access).delete(definition_id, expected_version=version)
    await session.commit()
