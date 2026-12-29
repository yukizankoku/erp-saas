"""Endpoint `/api/v1/numbering/*`: seri penomoran (CORE-SEQ-01, ADR 0011). Controller tipis.

Company/cabang di luar `X-Company-Id` atau scope = 404 (baca/ubah). Seri company (cabang NULL)
hanya terlihat/bisa ditulis dengan scope company penuh. Nonaktifkan = `PATCH {"active": false}`.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.framework.http_version import IfMatch, set_etag
from app.framework.resource_registry import numbered_keys
from app.modules.iam.access import AccessContext, match_active_company, require_permission
from app.modules.numbering.permissions import NUMBERING_CONFIGURE, NUMBERING_VIEW
from app.modules.numbering.schemas import (
    DocTypeList,
    PreviewRead,
    PreviewRequest,
    SeriesCreate,
    SeriesPage,
    SeriesRead,
    SeriesUpdate,
)
from app.modules.numbering.service import NumberingService

router = APIRouter(prefix="/numbering", tags=["numbering"])

Session = Annotated[AsyncSession, Depends(get_session)]
PageNo = Annotated[int, Query(ge=1, le=10_000)]
PageSize = Annotated[int, Query(ge=1, le=200)]
DocType = Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_.]{0,63}$")]
View = Annotated[AccessContext, Depends(require_permission(NUMBERING_VIEW))]
Configure = Annotated[AccessContext, Depends(require_permission(NUMBERING_CONFIGURE))]


@router.get("/doc-types", response_model=DocTypeList)
async def list_doc_types(access: View) -> DocTypeList:
    """Bantuan mengisi `doc_type` seri: hanya data yang boleh dilihat pemanggil."""
    return DocTypeList(items=[k for k in numbered_keys() if f"{k}.view" in access.permissions])


@router.get("/series", response_model=SeriesPage)
async def list_series(
    _: View,
    session: Session,
    page: PageNo = 1,
    page_size: PageSize = 50,
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    doc_type: DocType = None,
    active: bool | None = None,
) -> SeriesPage:
    result = await NumberingService(session).list_series(
        page=page,
        page_size=page_size,
        company_id=company_id,
        branch_id=branch_id,
        doc_type=doc_type,
        active=active,
    )
    return SeriesPage(
        items=[SeriesRead.model_validate(s) for s in result.items],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
    )


@router.get("/series/{series_id}", response_model=SeriesRead)
async def get_series(series_id: UUID, _: View, session: Session, response: Response) -> SeriesRead:
    out = SeriesRead.model_validate(await NumberingService(session).get_series(series_id))
    set_etag(response, out.version)
    return out


@router.post("/series", response_model=SeriesRead, status_code=status.HTTP_201_CREATED)
async def create_series(
    body: SeriesCreate, access: Configure, session: Session, response: Response
) -> SeriesRead:
    match_active_company(access, body.company_id)
    out = SeriesRead.model_validate(await NumberingService(session).create_series(body))
    await session.commit()
    set_etag(response, out.version)
    return out


@router.patch("/series/{series_id}", response_model=SeriesRead)
async def update_series(
    series_id: UUID,
    body: SeriesUpdate,
    _: Configure,
    version: IfMatch,
    session: Session,
    response: Response,
) -> SeriesRead:
    series = await NumberingService(session).update_series(
        series_id, body, expected_version=version
    )
    out = SeriesRead.model_validate(series)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.post("/preview", response_model=PreviewRead)
async def preview_number(body: PreviewRequest, access: Configure, session: Session) -> PreviewRead:
    """Contoh nomor untuk sebuah pola; tidak menulis apa pun."""
    match_active_company(access, body.company_id)
    sample = await NumberingService(session).preview(
        body.pattern, body.reset_period, body.company_id, body.branch_id
    )
    return PreviewRead(sample=sample)
