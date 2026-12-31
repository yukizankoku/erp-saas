"""Rute akuntansi di luar hasil generate: pasang template bagan akun (ACC-01)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.framework.errors import preferred_language
from app.modules.accounting.account_service import AccountService
from app.modules.accounting.schemas import TemplateInstall, TemplateInstalled
from app.modules.enablement.guard import require_module
from app.modules.iam.access import AccessContext, match_active_company, require_permission

router = APIRouter(prefix="/accounting", tags=["accounting"])

Session = Annotated[AsyncSession, Depends(get_session)]
Create = Annotated[AccessContext, Depends(require_permission("accounting.account.create"))]
Module = Annotated[None, Depends(require_module("accounting"))]


@router.post(
    "/account-templates", response_model=TemplateInstalled, status_code=status.HTTP_201_CREATED
)
async def install_account_template(
    body: TemplateInstall, access: Create, _module: Module, session: Session, request: Request
) -> TemplateInstalled:
    """Hanya untuk perusahaan yang belum punya akun (409 bila sudah). Nama akun mengikuti
    `Accept-Language`."""
    match_active_company(access, body.company_id)
    language = preferred_language(request.headers.get("accept-language"))
    created = await AccountService(session).install_template(
        body.company_id, body.template, language
    )
    await session.commit()
    return TemplateInstalled(created=created)
