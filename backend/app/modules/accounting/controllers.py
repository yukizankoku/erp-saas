"""Rute akuntansi di luar hasil generate: template bagan akun (ACC-01) dan periode (ACC-04)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.framework.errors import preferred_language
from app.modules.accounting.account_service import AccountService
from app.modules.accounting.period_service import Periods, PeriodService
from app.modules.accounting.schemas import (
    PeriodClose,
    PeriodReopen,
    PeriodsRead,
    TemplateInstall,
    TemplateInstalled,
)
from app.modules.enablement.guard import require_module
from app.modules.iam.access import AccessContext, match_active_company, require_permission

router = APIRouter(prefix="/accounting", tags=["accounting"])

Session = Annotated[AsyncSession, Depends(get_session)]
Create = Annotated[AccessContext, Depends(require_permission("accounting.account.create"))]
PERIOD_EDIT, PERIOD_REOPEN = "accounting.period.edit", "accounting.period.configure"
PeriodView = Annotated[AccessContext, Depends(require_permission("accounting.period.view"))]
PeriodEdit = Annotated[AccessContext, Depends(require_permission(PERIOD_EDIT))]
PeriodConfigure = Annotated[AccessContext, Depends(require_permission(PERIOD_REOPEN))]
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


def _periods(company_id: UUID, periods: Periods, access: AccessContext) -> PeriodsRead:
    # Mengubah kunci butuh akses ke seluruh perusahaan (PeriodService), bukan satu cabang.
    whole = access.scope.all or company_id in access.scope.full_companies
    return PeriodsRead(
        company_id=company_id,
        locked_until=periods.locked_until,
        closable_until=periods.closable_until,
        fiscal_year_start_month=periods.fiscal_year_start_month,
        can_close=whole and PERIOD_EDIT in access.permissions,
        can_reopen=whole and PERIOD_REOPEN in access.permissions,
    )


@router.get("/periods", response_model=PeriodsRead)
async def read_periods(
    company_id: UUID, access: PeriodView, _module: Module, session: Session
) -> PeriodsRead:
    match_active_company(access, company_id)
    return _periods(company_id, await PeriodService(session).get(company_id), access)


@router.post("/periods/close", response_model=PeriodsRead)
async def close_period(
    body: PeriodClose, access: PeriodEdit, _module: Module, session: Session
) -> PeriodsRead:
    """Bulan sebelumnya ikut tertutup. 409 `record.version_conflict` bila kuncinya sudah berubah."""
    match_active_company(access, body.company_id)
    periods = await PeriodService(session).close(
        body.company_id, body.until, expected=body.expected
    )
    await session.commit()
    return _periods(body.company_id, periods, access)


@router.post("/periods/reopen", response_model=PeriodsRead)
async def reopen_period(
    body: PeriodReopen, access: PeriodConfigure, _module: Module, session: Session
) -> PeriodsRead:
    """Bulan sesudahnya ikut terbuka. Alasannya tercatat di log audit."""
    match_active_company(access, body.company_id)
    periods = await PeriodService(session).reopen(
        body.company_id, body.until, expected=body.expected, reason=body.reason
    )
    await session.commit()
    return _periods(body.company_id, periods, access)
