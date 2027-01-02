"""Rute jurnal manual (ACC-02) dan pemetaan peran akun (ACC-03). Controller tipis."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.framework.http_version import IfMatch, set_etag
from app.framework.list_query import ListParams, list_params_dependency
from app.framework.resource import page_meta
from app.framework.resource_registry import reference_labels
from app.modules.accounting.account_roles import ROLE_TYPES, AccountRoleService
from app.modules.accounting.journal_schemas import (
    AccountRoleRead,
    AccountRoleSet,
    AccountRolesRead,
    JournalCreate,
    JournalDetail,
    JournalPage,
    JournalRead,
    JournalReverse,
    JournalUpdate,
)
from app.modules.accounting.manual_journal_service import ManualJournalService
from app.modules.enablement.guard import require_module
from app.modules.iam.access import AccessContext, match_active_company, require_permission

router = APIRouter(prefix="/accounting", tags=["accounting"])

Session = Annotated[AsyncSession, Depends(get_session)]
Params = Annotated[ListParams, Depends(list_params_dependency())]
Module = Annotated[None, Depends(require_module("accounting"))]
View = Annotated[AccessContext, Depends(require_permission("accounting.journal.view"))]
Create = Annotated[AccessContext, Depends(require_permission("accounting.journal.create"))]
Edit = Annotated[AccessContext, Depends(require_permission("accounting.journal.edit"))]
Delete = Annotated[AccessContext, Depends(require_permission("accounting.journal.delete"))]
Post = Annotated[AccessContext, Depends(require_permission("accounting.journal.approve"))]
Reverse = Annotated[AccessContext, Depends(require_permission("accounting.journal.configure"))]
RoleView = Annotated[AccessContext, Depends(require_permission("accounting.account_role.view"))]
RoleSet = Annotated[AccessContext, Depends(require_permission("accounting.account_role.configure"))]


async def _saved(
    service: ManualJournalService, journal_id: UUID, response: Response
) -> JournalDetail:
    """Commit lalu jawab dengan keadaan tersimpan."""
    out = await service.detail(await service.get(journal_id))
    await service.session.commit()
    set_etag(response, out.version)
    return out


@router.get("/journals", response_model=JournalPage)
async def list_journals(
    access: View,
    _module: Module,
    session: Session,
    params: Params,
    company_id: UUID | None = None,
) -> JournalPage:
    result = await ManualJournalService(session).list(params, access.permissions, company_id)
    items = [JournalRead.model_validate(item) for item in result.items]
    return JournalPage(**page_meta(result), items=items)


@router.post("/journals", response_model=JournalDetail, status_code=status.HTTP_201_CREATED)
async def create_journal(
    body: JournalCreate, access: Create, _module: Module, session: Session, response: Response
) -> JournalDetail:
    match_active_company(access, body.company_id)
    service = ManualJournalService(session)
    journal = await service.create(body)
    return await _saved(service, journal.id, response)


@router.get("/journals/{journal_id}", response_model=JournalDetail)
async def get_journal(
    journal_id: UUID, _: View, _module: Module, session: Session, response: Response
) -> JournalDetail:
    service = ManualJournalService(session)
    out = await service.detail(await service.get(journal_id))
    set_etag(response, out.version)
    return out


@router.patch("/journals/{journal_id}", response_model=JournalDetail)
async def update_journal(
    journal_id: UUID,
    body: JournalUpdate,
    _: Edit,
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> JournalDetail:
    service = ManualJournalService(session)
    await service.update(journal_id, body, expected_version=version)
    return await _saved(service, journal_id, response)


@router.delete("/journals/{journal_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_journal(
    journal_id: UUID, _: Delete, _module: Module, version: IfMatch, session: Session
) -> Response:
    await ManualJournalService(session).delete(journal_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/journals/{journal_id}/post", response_model=JournalDetail)
async def post_journal(
    journal_id: UUID,
    _: Post,
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> JournalDetail:
    service = ManualJournalService(session)
    await service.post(journal_id, expected_version=version)
    return await _saved(service, journal_id, response)


@router.post(
    "/journals/{journal_id}/reverse",
    response_model=JournalDetail,
    status_code=status.HTTP_201_CREATED,
)
async def reverse_journal(
    journal_id: UUID,
    body: JournalReverse,
    _: Reverse,
    _module: Module,
    session: Session,
    response: Response,
) -> JournalDetail:
    """Menjawab jurnal baliknya."""
    service = ManualJournalService(session)
    reversal = await service.reverse(journal_id, body)
    return await _saved(service, reversal.id, response)


async def _roles(session: AsyncSession, company_id: UUID) -> AccountRolesRead:
    mapped = await AccountRoleService(session).roles(company_id)
    labels = await reference_labels(session, "accounting.account", mapped.values(), with_code=True)
    items = [
        AccountRoleRead(
            role=role,
            account_id=mapped.get(role),
            account_label=labels.get(mapped[role]) if role in mapped else None,
            account_types=sorted(types),
        )
        for role, types in ROLE_TYPES.items()
    ]
    return AccountRolesRead(company_id=company_id, items=items)


@router.get("/account-roles", response_model=AccountRolesRead)
async def list_account_roles(
    company_id: UUID, access: RoleView, _module: Module, session: Session
) -> AccountRolesRead:
    match_active_company(access, company_id)
    return await _roles(session, company_id)


@router.put("/account-roles/{role}", response_model=AccountRolesRead)
async def set_account_role(
    role: str, body: AccountRoleSet, access: RoleSet, _module: Module, session: Session
) -> AccountRolesRead:
    match_active_company(access, body.company_id)
    await AccountRoleService(session).set_role(body.company_id, role, body.account_id)
    out = await _roles(session, body.company_id)
    await session.commit()
    return out
