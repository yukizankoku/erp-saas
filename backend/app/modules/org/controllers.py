"""Endpoint `/api/v1/org/*`: company, cabang, gudang (P1-02, PRD §6.4/§7.1). Controller tipis.

Setiap endpoint `require_permission` (membuka konteks tenant+scope; `X-Company-Id` opsional →
company aktif membatasi list cabang/gudang, bukan list company). Update memakai `If-Match: <versi>`
(optimistic locking, ADR 0004); respons membawa `ETag`. Hapus bukan di sini (Recycle Bin).
"""

import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response, status
from pydantic import StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.framework.errors import PreconditionRequired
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
    WarehouseCreate,
    WarehousePage,
    WarehouseRead,
    WarehouseUpdate,
)
from app.modules.org.services import BranchService, CompanyService, WarehouseService

router = APIRouter(prefix="/org", tags=["org"])

Session = Annotated[AsyncSession, Depends(get_session)]
PageNo = Annotated[int, Query(ge=1, le=10_000)]
PageSize = Annotated[int, Query(ge=1, le=200)]

SearchQ = Annotated[
    str | None,
    StringConstraints(strip_whitespace=True, max_length=100),
    Query(description="Cari kode/nama (tanpa huruf besar-kecil); kosong = tanpa filter."),
]

_IF_MATCH = re.compile(r'(?:W/)?"?(\d{1,9})"?')


def _expected_version(if_match: Annotated[str | None, Header(alias="If-Match")] = None) -> int:
    match = _IF_MATCH.fullmatch((if_match or "").strip())
    if match is None:
        raise PreconditionRequired()
    return int(match.group(1))


IfMatch = Annotated[int, Depends(_expected_version)]


def _perm(code: str) -> object:
    return Depends(require_permission(code))


def _etag(response: Response, version: int) -> None:
    response.headers["ETag"] = f'"{version}"'


# ------------------------------------------------------------------ company
@router.get("/companies", response_model=CompanyPage)
async def list_companies(
    _: Annotated[AccessContext, _perm("org.company.view")],
    session: Session,
    q: SearchQ = None,
    page: PageNo = 1,
    page_size: PageSize = 50,
) -> CompanyPage:
    result = await CompanyService(session).list(page=page, page_size=page_size, q=q)
    return CompanyPage(
        items=[CompanyRead.model_validate(c) for c in result.items],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
    )


@router.post("/companies", response_model=CompanyRead, status_code=status.HTTP_201_CREATED)
async def create_company(
    body: CompanyCreate,
    _: Annotated[AccessContext, _perm("org.company.create")],
    session: Session,
    response: Response,
) -> CompanyRead:
    company = await CompanyService(session).create(body)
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
    response: Response,
) -> CompanyRead:
    company = await CompanyService(session).update(company_id, body, expected_version=version)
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


# ------------------------------------------------------------------ branch
@router.get("/branches", response_model=BranchPage)
async def list_branches(
    _: Annotated[AccessContext, _perm("org.branch.view")],
    session: Session,
    company_id: UUID | None = None,
    q: SearchQ = None,
    page: PageNo = 1,
    page_size: PageSize = 50,
) -> BranchPage:
    result = await BranchService(session).list(
        page=page, page_size=page_size, company_id=company_id, q=q
    )
    return BranchPage(
        items=[BranchRead.model_validate(b) for b in result.items],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
    )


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


# ------------------------------------------------------------------ warehouse
@router.get("/warehouses", response_model=WarehousePage)
async def list_warehouses(
    _: Annotated[AccessContext, _perm("org.warehouse.view")],
    session: Session,
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    q: SearchQ = None,
    page: PageNo = 1,
    page_size: PageSize = 50,
) -> WarehousePage:
    result = await WarehouseService(session).list(
        page=page, page_size=page_size, company_id=company_id, branch_id=branch_id, q=q
    )
    return WarehousePage(
        items=[WarehouseRead.model_validate(w) for w in result.items],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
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
