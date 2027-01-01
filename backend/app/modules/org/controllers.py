"""Endpoint `/api/v1/org/*`: company, cabang, gudang (P1-02, PRD §6.4/§7.1). Controller tipis.

Setiap endpoint `require_permission` (membuka konteks tenant+scope; `X-Company-Id` opsional →
company aktif membatasi list cabang/gudang, bukan list company), kecuali `/companies/choices` yang
cukup keanggotaan tenant. Update memakai `If-Match: <versi>`
(optimistic locking, ADR 0004); respons membawa `ETag`. `DELETE` = soft delete (If-Match wajib,
204); record masuk Recycle Bin, dipulihkan/dipurge lewat `/api/v1/recycle-bin`. Induk yang masih
punya anak aktif → 409 `record.in_use`.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.iam.markers import allow_when_archived
from app.core.ports.providers import get_storage_provider
from app.core.ports.storage import ObjectStorage
from app.framework.attachments.schemas import UploadTarget
from app.framework.body_limit import SELF_LIMITED
from app.framework.http_version import IfMatch, set_etag
from app.framework.list_export import EXPORT_RESPONSES, ExportParams, export_params
from app.framework.list_import import (
    IMPORT_BODY,
    IMPORT_RESPONSES,
    TEMPLATE_RESPONSES,
    ImportParams,
    ImportReport,
    import_file,
    import_params,
    import_template,
)
from app.framework.list_query import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE,
    MAX_PAGE_SIZE,
    ListParams,
    list_params_dependency,
)
from app.framework.resource import page_meta, read_records
from app.framework.resource_files import ResourceImport, export_resource
from app.modules.iam.access import (
    AccessContext,
    match_active_company,
    require_member,
    require_permission,
)
from app.modules.org.schemas import (
    BranchCreate,
    BranchPage,
    BranchRead,
    BranchUpdate,
    CompanyChoice,
    CompanyChoicePage,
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
from app.modules.org.services import (
    BranchService,
    CompanyService,
    WarehouseService,
)

router = APIRouter(prefix="/org", tags=["org"])

Session = Annotated[AsyncSession, Depends(get_session)]
Storage = Annotated[Callable[[], ObjectStorage], Depends(get_storage_provider)]
AppSettings = Annotated[Settings, Depends(get_settings)]
# `q` org sudah dipakai sejak sebelum grammar baku (1..100 karakter) → min 1 demi kompatibilitas.
Params = Annotated[ListParams, Depends(list_params_dependency(q_min_length=1))]
Export = Annotated[ExportParams, Depends(export_params)]
Import = Annotated[ImportParams, Depends(import_params)]


def _perm(code: str) -> object:
    return Depends(require_permission(code))


# ------------------------------------------------------------------ company
@router.get("/companies", response_model=CompanyPage)
async def list_companies(
    access: Annotated[AccessContext, _perm("org.company.view")],
    session: Session,
    params: Params,
) -> CompanyPage:
    result = await CompanyService(session).list(params, access.permissions, access=access)
    return CompanyPage(
        **page_meta(result), items=await read_records(CompanyRead, result.items, session, access)
    )


@router.get("/companies/choices", response_model=CompanyChoicePage)
async def company_choices(
    access: Annotated[AccessContext, Depends(require_member(company="none"))],
    session: Session,
    page: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> CompanyChoicePage:
    """Isi pemilih perusahaan: setiap anggota, hanya kode dan nama, hanya dalam cakupannya
    (keputusan PO, ADR 0008 §13). `X-Company-Id` diabaikan: pilihan basi tak menggagalkannya."""
    result = await CompanyService(session).choices(page, page_size)
    items = [CompanyChoice.model_validate(c, from_attributes=True) for c in result.items]
    return CompanyChoicePage(**page_meta(result), items=items)


@router.post("/companies", response_model=CompanyRead, status_code=status.HTTP_201_CREATED)
async def create_company(
    body: CompanyCreate,
    access: Annotated[AccessContext, _perm("org.company.create")],
    session: Session,
    storage: Storage,
    response: Response,
) -> CompanyRead:
    company = await CompanyService(session, storage).create(body, access=access)
    (out,) = await read_records(CompanyRead, [company], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/companies/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def company_import_template(
    access: Annotated[AccessContext, _perm("org.company.import")],
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "org.company"), request
    )


@router.post(
    "/companies/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_companies(
    access: Annotated[AccessContext, _perm("org.company.import")],
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "org.company")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


# Sebelum `/companies/{company_id}` agar "export" tidak dibaca sebagai id.
@router.get("/companies/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_companies(
    access: Annotated[AccessContext, _perm("org.company.export")],
    session: Session,
    params: Params,
    export: Export,
) -> Response:
    out = await export_resource(session, access, "org.company", params, export)
    await session.commit()  # event audit `export`
    return out


@router.get("/companies/{company_id}", response_model=CompanyRead)
async def get_company(
    company_id: UUID,
    access: Annotated[AccessContext, _perm("org.company.view")],
    session: Session,
    response: Response,
) -> CompanyRead:
    (out,) = await read_records(
        CompanyRead, [await CompanyService(session).get(company_id)], session, access
    )
    set_etag(response, out.version)
    return out


@router.patch("/companies/{company_id}", response_model=CompanyRead)
async def update_company(
    company_id: UUID,
    body: CompanyUpdate,
    access: Annotated[AccessContext, _perm("org.company.edit")],
    version: IfMatch,
    session: Session,
    storage: Storage,
    response: Response,
) -> CompanyRead:
    service = CompanyService(session, storage)
    company = await service.update(company_id, body, expected_version=version, access=access)
    (out,) = await read_records(CompanyRead, [company], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.patch("/companies/{company_id}/settings", response_model=CompanyRead)
async def update_company_settings(
    company_id: UUID,
    body: CompanySettingsPatch,
    access: Annotated[AccessContext, _perm("org.company.configure")],
    version: IfMatch,
    session: Session,
    response: Response,
) -> CompanyRead:
    service = CompanyService(session)
    await service.update_settings(company_id, body.settings, expected_version=version)
    (out,) = await read_records(CompanyRead, [await service.get(company_id)], session, access)
    await session.commit()
    set_etag(response, out.version)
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
    settings: AppSettings,
) -> LogoUploadResponse:
    key, up = await CompanyService(session, storage).request_logo_upload(
        company_id, body.content_type, body.size, settings
    )
    await session.commit()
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
    result = await BranchService(session).list(
        params, access.permissions, company_id=company_id, access=access
    )
    return BranchPage(
        **page_meta(result), items=await read_records(BranchRead, result.items, session, access)
    )


@router.post("/branches", response_model=BranchRead, status_code=status.HTTP_201_CREATED)
async def create_branch(
    body: BranchCreate,
    access: Annotated[AccessContext, _perm("org.branch.create")],
    session: Session,
    response: Response,
) -> BranchRead:
    match_active_company(access, body.company_id)
    (out,) = await read_records(
        BranchRead, [await BranchService(session).create(body, access=access)], session, access
    )
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/branches/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def branch_import_template(
    access: Annotated[AccessContext, _perm("org.branch.import")],
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "org.branch"), request
    )


@router.post(
    "/branches/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_branches(
    access: Annotated[AccessContext, _perm("org.branch.import")],
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "org.branch")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


# Sebelum `/branches/{branch_id}` agar "export" tidak dibaca sebagai id.
@router.get("/branches/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_branches(
    access: Annotated[AccessContext, _perm("org.branch.export")],
    session: Session,
    params: Params,
    export: Export,
    company_id: UUID | None = None,
) -> Response:
    out = await export_resource(
        session, access, "org.branch", params, export, company_id=company_id
    )
    await session.commit()  # event audit `export`
    return out


@router.get("/branches/{branch_id}", response_model=BranchRead)
async def get_branch(
    branch_id: UUID,
    access: Annotated[AccessContext, _perm("org.branch.view")],
    session: Session,
    response: Response,
) -> BranchRead:
    (out,) = await read_records(
        BranchRead, [await BranchService(session).get(branch_id)], session, access
    )
    set_etag(response, out.version)
    return out


@router.patch("/branches/{branch_id}", response_model=BranchRead)
async def update_branch(
    branch_id: UUID,
    body: BranchUpdate,
    access: Annotated[AccessContext, _perm("org.branch.edit")],
    version: IfMatch,
    session: Session,
    response: Response,
) -> BranchRead:
    branch = await BranchService(session).update(
        branch_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(BranchRead, [branch], session, access)
    await session.commit()
    set_etag(response, out.version)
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
        params, access.permissions, company_id=company_id, branch_id=branch_id, access=access
    )
    return WarehousePage(
        **page_meta(result), items=await read_records(WarehouseRead, result.items, session, access)
    )


@router.post("/warehouses", response_model=WarehouseRead, status_code=status.HTTP_201_CREATED)
async def create_warehouse(
    body: WarehouseCreate,
    access: Annotated[AccessContext, _perm("org.warehouse.create")],
    session: Session,
    response: Response,
) -> WarehouseRead:
    match_active_company(access, body.company_id)
    (out,) = await read_records(
        WarehouseRead,
        [await WarehouseService(session).create(body, access=access)],
        session,
        access,
    )
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/warehouses/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def warehouse_import_template(
    access: Annotated[AccessContext, _perm("org.warehouse.import")],
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "org.warehouse"), request
    )


@router.post(
    "/warehouses/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_warehouses(
    access: Annotated[AccessContext, _perm("org.warehouse.import")],
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "org.warehouse")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


# Sebelum `/warehouses/{warehouse_id}` agar "export" tidak dibaca sebagai id.
@router.get("/warehouses/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_warehouses(
    access: Annotated[AccessContext, _perm("org.warehouse.export")],
    session: Session,
    params: Params,
    export: Export,
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
) -> Response:
    out = await export_resource(
        session, access, "org.warehouse", params, export, company_id=company_id, branch_id=branch_id
    )
    await session.commit()  # event audit `export`
    return out


@router.get("/warehouses/{warehouse_id}", response_model=WarehouseRead)
async def get_warehouse(
    warehouse_id: UUID,
    access: Annotated[AccessContext, _perm("org.warehouse.view")],
    session: Session,
    response: Response,
) -> WarehouseRead:
    (out,) = await read_records(
        WarehouseRead, [await WarehouseService(session).get(warehouse_id)], session, access
    )
    set_etag(response, out.version)
    return out


@router.patch("/warehouses/{warehouse_id}", response_model=WarehouseRead)
async def update_warehouse(
    warehouse_id: UUID,
    body: WarehouseUpdate,
    access: Annotated[AccessContext, _perm("org.warehouse.edit")],
    version: IfMatch,
    session: Session,
    response: Response,
) -> WarehouseRead:
    warehouse = await WarehouseService(session).update(
        warehouse_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(WarehouseRead, [warehouse], session, access)
    await session.commit()
    set_etag(response, out.version)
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
