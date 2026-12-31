# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.iam.markers import allow_when_archived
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
from app.framework.list_query import ListParams, list_params_dependency
from app.framework.resource import page_meta, read_records
from app.framework.resource_files import ResourceImport, export_resource
from app.modules.accounting.account_service import AccountService
from app.modules.accounting.generated import resources as _resources  # noqa: F401
from app.modules.accounting.generated.schemas import (
    AccountCreate,
    AccountPage,
    AccountRead,
    AccountUpdate,
)
from app.modules.enablement.guard import require_module
from app.modules.iam.access import AccessContext, match_active_company, require_permission

router = APIRouter(prefix="/accounting", tags=["accounting"])

Session = Annotated[AsyncSession, Depends(get_session)]
Params = Annotated[ListParams, Depends(list_params_dependency())]
Export = Annotated[ExportParams, Depends(export_params)]
Import = Annotated[ImportParams, Depends(import_params)]
# Ditulis setelah izin di tiap endpoint: izinlah yang menetapkan tenant (ADR 0012 §4).
Module = Annotated[None, Depends(require_module("accounting"))]


def _perm(code: str) -> object:
    return Depends(require_permission(code))


@router.get("/accounts", response_model=AccountPage)
async def list_accounts(
    access: Annotated[AccessContext, _perm("accounting.account.view")],
    _module: Module,
    session: Session,
    params: Params,
    company_id: UUID | None = None,
    parent_id: UUID | None = None,
) -> AccountPage:
    result = await AccountService(session).list(
        params, access.permissions, access=access, company_id=company_id, parent_id=parent_id
    )
    items = await read_records(AccountRead, result.items, session, access)
    return AccountPage(**page_meta(result), items=items)


@router.post("/accounts", response_model=AccountRead, status_code=status.HTTP_201_CREATED)
async def create_account(
    body: AccountCreate,
    access: Annotated[AccessContext, _perm("accounting.account.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> AccountRead:
    match_active_company(access, body.company_id)
    record = await AccountService(session).create(body, access=access)
    (out,) = await read_records(AccountRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/accounts/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def account_import_template(
    access: Annotated[AccessContext, _perm("accounting.account.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "accounting.account"), request
    )


@router.post(
    "/accounts/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_accounts(
    access: Annotated[AccessContext, _perm("accounting.account.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "accounting.account")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/accounts/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_accounts(
    access: Annotated[AccessContext, _perm("accounting.account.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
    company_id: UUID | None = None,
    parent_id: UUID | None = None,
) -> Response:
    out = await export_resource(
        session,
        access,
        "accounting.account",
        params,
        export,
        company_id=company_id,
        parent_id=parent_id,
    )
    await session.commit()  # event audit `export`
    return out


@router.get("/accounts/{account_id}", response_model=AccountRead)
async def get_account(
    account_id: UUID,
    access: Annotated[AccessContext, _perm("accounting.account.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> AccountRead:
    record = await AccountService(session).get(account_id)
    (out,) = await read_records(AccountRead, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("/accounts/{account_id}", response_model=AccountRead)
async def update_account(
    account_id: UUID,
    body: AccountUpdate,
    access: Annotated[AccessContext, _perm("accounting.account.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> AccountRead:
    record = await AccountService(session).update(
        account_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(AccountRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    account_id: UUID,
    _: Annotated[AccessContext, _perm("accounting.account.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await AccountService(session).soft_delete(account_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
