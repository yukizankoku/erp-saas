"""Endpoint `/api/v1/org/*`: company, cabang, gudang (P1-02, PRD §6.4/§7.1). Controller tipis.

Setiap endpoint `require_permission` (membuka konteks tenant+scope; `X-Company-Id` opsional →
company aktif membatasi list cabang/gudang, bukan list company). Update memakai `If-Match: <versi>`
(optimistic locking, ADR 0004); respons membawa `ETag`. `DELETE` = soft delete (If-Match wajib,
204); record masuk Recycle Bin, dipulihkan/dipurge lewat `/api/v1/recycle-bin`. Induk yang masih
punya anak aktif → 409 `org.in_use`.
"""

import re
from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.ports.providers import get_storage_provider
from app.core.ports.storage import ObjectStorage
from app.framework.attachments.schemas import UploadTarget
from app.framework.errors import PreconditionRequired
from app.framework.list_query import ListParams, ListResult, list_params_dependency
from app.modules.iam.access import AccessContext, match_active_company, require_permission
from app.modules.org.schemas import (
    BranchCreate,
    BranchPage,
    BranchRead,
    BranchUpdate,
    CompanyCreate,
    CompanyPage,
    CompanyRead,
    CompanySettingsPatch,
    CompanyUpdate,
    LogoDownloadResponse,
    LogoUploadRequest,
    LogoUploadResponse,
    WarehouseCreate,
    WarehousePage,
    WarehouseRead,
    WarehouseUpdate,
)
from app.modules.org.services import BranchService, CompanyService, WarehouseService

router = APIRouter(prefix="/org", tags=["org"])

Session = Annotated[AsyncSession, Depends(get_session)]
Storage = Annotated[Callable[[], ObjectStorage], Depends(get_storage_provider)]
AppSettings = Annotated[Settings, Depends(get_settings)]
# `q` org sudah dipakai sejak sebelum grammar baku (1..100 karakter) → min 1 demi kompatibilitas.
Params = Annotated[ListParams, Depends(list_params_dependency(q_min_length=1))]

_IF_MATCH = re.compile(r'(?:W/)?"?(\d{1,9})"?')


def _expected_version(if_match: Annotated[str | None, Header(alias="If-Match")] = None) -> int:
    match = _IF_MATCH.fullmatch((if_match or "").strip())
    if match is None:
        raise PreconditionRequired()
    return int(match.group(1))


IfMatch = Annotated[int, Depends(_expected_version)]


def _perm(code: str) -> object:
    return Depends(require_permission(code))


def _page(result: ListResult[Any]) -> dict[str, Any]:
    """Metadata halaman (tanpa `items`) dari hasil grammar list."""
    return {
        "page": result.page,
        "page_size": result.page_size,
        "has_more": result.has_more,
        "total": result.total,
        "total_exact": result.total_exact,
        "groups": result.groups,
        "groups_truncated": result.groups_truncated,
    }


def _etag(response: Response, version: int) -> None:
    response.headers["ETag"] = f'"{version}"'


# ------------------------------------------------------------------ company
@router.get("/companies", response_model=CompanyPage)
async def list_companies(
    access: Annotated[AccessContext, _perm("org.company.view")],
    session: Session,
    params: Params,
) -> CompanyPage:
    result = await CompanyService(session).list(params, access.permissions)
    return CompanyPage(**_page(result), items=[CompanyRead.model_validate(c) for c in result.items])


@router.post("/companies", response_model=CompanyRead, status_code=status.HTTP_201_CREATED)
async def create_company(
    body: CompanyCreate,
    _: Annotated[AccessContext, _perm("org.company.create")],
    session: Session,
    storage: Storage,
    response: Response,
) -> CompanyRead:
    company = await CompanyService(session, storage).create(body)
    out = CompanyRead.model_validate(company)
    await session.commit()
    _etag(response, out.version)
    return out


@router.get("/companies/{company_id}", response_model=CompanyRead)
async def get_company(
    company_id: UUID,
    _: Annotated[AccessContext, _perm("org.company.view")],
    session: Session,
    response: Response,
) -> CompanyRead:
    out = CompanyRead.model_validate(await CompanyService(session).get(company_id))
    _etag(response, out.version)
    return out


@router.patch("/companies/{company_id}", response_model=CompanyRead)
async def update_company(
    company_id: UUID,
    body: CompanyUpdate,
    _: Annotated[AccessContext, _perm("org.company.edit")],
    version: IfMatch,
    session: Session,
    storage: Storage,
    response: Response,
) -> CompanyRead:
    service = CompanyService(session, storage)
    company = await service.update(company_id, body, expected_version=version)
    out = CompanyRead.model_validate(company)
    await session.commit()
    _etag(response, out.version)
    return out


@router.patch("/companies/{company_id}/settings", response_model=CompanyRead)
async def update_company_settings(
    company_id: UUID,
    body: CompanySettingsPatch,
    _: Annotated[AccessContext, _perm("org.company.configure")],
    version: IfMatch,
    session: Session,
    response: Response,
) -> CompanyRead:
    service = CompanyService(session)
    await service.update_settings(company_id, body.settings, expected_version=version)
    out = CompanyRead.model_validate(await service.get(company_id))
    await session.commit()
    _etag(response, out.version)
    return out


@router.delete("/companies/{company_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_company(
    company_id: UUID,
    _: Annotated[AccessContext, _perm("org.company.delete")],
    version: IfMatch,
    session: Session,
) -> Response:
    await CompanyService(session).soft_delete(company_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/companies/{company_id}/logo/upload-url", response_model=LogoUploadResponse)
async def request_logo_upload(
    company_id: UUID,
    body: LogoUploadRequest,
    _: Annotated[AccessContext, _perm("org.company.edit")],
    session: Session,
    storage: Storage,
) -> LogoUploadResponse:
    key, up = await CompanyService(session, storage).request_logo_upload(
        company_id, body.content_type, body.size
    )
    return LogoUploadResponse(
        logo_key=key,
        upload=UploadTarget(
            url=up.url, method=up.method, headers=up.headers, expires_at=up.expires_at
        ),
    )


@router.get("/companies/{company_id}/logo/download-url", response_model=LogoDownloadResponse)
async def logo_download_url(
    company_id: UUID,
    _: Annotated[AccessContext, _perm("org.company.view")],
    session: Session,
    storage: Storage,
    settings: AppSettings,
) -> LogoDownloadResponse:
    link = await CompanyService(session, storage).logo_download_url(
        company_id, settings.attachment_download_url_ttl_seconds
    )
    return LogoDownloadResponse(url=link.url, expires_at=link.expires_at)


# ------------------------------------------------------------------ branch
@router.get("/branches", response_model=BranchPage)
async def list_branches(
    access: Annotated[AccessContext, _perm("org.branch.view")],
    session: Session,
    params: Params,
    company_id: UUID | None = None,
) -> BranchPage:
    result = await BranchService(session).list(params, access.permissions, company_id=company_id)
    return BranchPage(**_page(result), items=[BranchRead.model_validate(b) for b in result.items])


@router.post("/branches", response_model=BranchRead, status_code=status.HTTP_201_CREATED)
async def create_branch(
    body: BranchCreate,
    access: Annotated[AccessContext, _perm("org.branch.create")],
    session: Session,
    response: Response,
) -> BranchRead:
    match_active_company(access, body.company_id)
    out = BranchRead.model_validate(await BranchService(session).create(body))
    await session.commit()
    _etag(response, out.version)
    return out


@router.get("/branches/{branch_id}", response_model=BranchRead)
async def get_branch(
    branch_id: UUID,
    _: Annotated[AccessContext, _perm("org.branch.view")],
    session: Session,
    response: Response,
) -> BranchRead:
    out = BranchRead.model_validate(await BranchService(session).get(branch_id))
    _etag(response, out.version)
    return out


@router.patch("/branches/{branch_id}", response_model=BranchRead)
async def update_branch(
    branch_id: UUID,
    body: BranchUpdate,
    _: Annotated[AccessContext, _perm("org.branch.edit")],
    version: IfMatch,
    session: Session,
    response: Response,
) -> BranchRead:
    branch = await BranchService(session).update(branch_id, body, expected_version=version)
    out = BranchRead.model_validate(branch)
    await session.commit()
    _etag(response, out.version)
    return out


@router.delete("/branches/{branch_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_branch(
    branch_id: UUID,
    _: Annotated[AccessContext, _perm("org.branch.delete")],
    version: IfMatch,
    session: Session,
) -> Response:
    await BranchService(session).soft_delete(branch_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ warehouse
@router.get("/warehouses", response_model=WarehousePage)
async def list_warehouses(
    access: Annotated[AccessContext, _perm("org.warehouse.view")],
    session: Session,
    params: Params,
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
) -> WarehousePage:
    result = await WarehouseService(session).list(
        params, access.permissions, company_id=company_id, branch_id=branch_id
    )
    return WarehousePage(
        **_page(result), items=[WarehouseRead.model_validate(w) for w in result.items]
    )


@router.post("/warehouses", response_model=WarehouseRead, status_code=status.HTTP_201_CREATED)
async def create_warehouse(
    body: WarehouseCreate,
    access: Annotated[AccessContext, _perm("org.warehouse.create")],
    session: Session,
    response: Response,
) -> WarehouseRead:
    match_active_company(access, body.company_id)
    out = WarehouseRead.model_validate(await WarehouseService(session).create(body))
    await session.commit()
    _etag(response, out.version)
    return out


@router.get("/warehouses/{warehouse_id}", response_model=WarehouseRead)
async def get_warehouse(
    warehouse_id: UUID,
    _: Annotated[AccessContext, _perm("org.warehouse.view")],
    session: Session,
    response: Response,
) -> WarehouseRead:
    out = WarehouseRead.model_validate(await WarehouseService(session).get(warehouse_id))
    _etag(response, out.version)
    return out


@router.patch("/warehouses/{warehouse_id}", response_model=WarehouseRead)
async def update_warehouse(
    warehouse_id: UUID,
    body: WarehouseUpdate,
    _: Annotated[AccessContext, _perm("org.warehouse.edit")],
    version: IfMatch,
    session: Session,
    response: Response,
) -> WarehouseRead:
    warehouse = await WarehouseService(session).update(warehouse_id, body, expected_version=version)
    out = WarehouseRead.model_validate(warehouse)
    await session.commit()
    _etag(response, out.version)
    return out


@router.delete("/warehouses/{warehouse_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_warehouse(
    warehouse_id: UUID,
    _: Annotated[AccessContext, _perm("org.warehouse.delete")],
    version: IfMatch,
    session: Session,
) -> Response:
    await WarehouseService(session).soft_delete(warehouse_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
