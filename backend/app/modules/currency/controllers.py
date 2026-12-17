"""Endpoint `/api/v1/currency/*`: mata uang & kurs (P1-17, ADR 0016). Controller tipis.

`X-Company-Id` aktif: tulis kurs company lain ditolak 422 (`match_active_company`); lookup tanpa
`company_id` memakai company aktif (lalu fallback tenant-wide, di service).
"""

from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.currency.permissions import CURRENCY_CONFIGURE, CURRENCY_VIEW
from app.modules.currency.schemas import (
    AMOUNT_PATTERN,
    CURRENCY_PATTERN,
    CurrencyRead,
    RateLookup,
    RatePage,
    RateRead,
    RateSet,
    RateType,
)
from app.modules.currency.service import CurrencyService, RateFilter, RateLevel
from app.modules.iam.access import AccessContext, match_active_company, require_permission

router = APIRouter(prefix="/currency", tags=["currency"])

Session = Annotated[AsyncSession, Depends(get_session)]
PageNo = Annotated[int, Query(ge=1, le=10_000)]
PageSize = Annotated[int, Query(ge=1, le=200)]
View = Annotated[AccessContext, Depends(require_permission(CURRENCY_VIEW))]
Configure = Annotated[AccessContext, Depends(require_permission(CURRENCY_CONFIGURE))]


@router.get("/currencies", response_model=list[CurrencyRead])
async def list_currencies(
    _: View, session: Session, include_inactive: bool = False
) -> list[CurrencyRead]:
    rows = await CurrencyService(session).list_currencies(only_active=not include_inactive)
    return [CurrencyRead.model_validate(c) for c in rows]


Code = Annotated[str | None, Query(pattern=CURRENCY_PATTERN)]


@router.get("/rates", response_model=RatePage)
async def list_rates(
    access: View,
    session: Session,
    page: PageNo = 1,
    page_size: PageSize = 50,
    from_currency: Annotated[str | None, Query(alias="from", pattern=CURRENCY_PATTERN)] = None,
    to_currency: Annotated[str | None, Query(alias="to", pattern=CURRENCY_PATTERN)] = None,
    currency: Code = None,
    rate_type: RateType | None = None,
    company_id: UUID | None = None,
    level: RateLevel | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> RatePage:
    """Daftar kurs terlihat, terbaru dulu. Filter opsional (AND); `currency` = from ATAU to."""
    if company_id is not None:
        match_active_company(access, company_id)
    flt = RateFilter(
        from_currency=from_currency,
        to_currency=to_currency,
        currency=currency,
        rate_type=rate_type,
        company_id=company_id,
        level=level,
        date_from=date_from,
        date_to=date_to,
    )
    result = await CurrencyService(session).list_rates(
        permissions=access.permissions, page=page, page_size=page_size, flt=flt
    )
    return RatePage(
        items=[RateRead.model_validate(r) for r in result.items],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
    )


@router.put("/rates", response_model=RateRead)
async def set_rate(body: RateSet, access: Configure, session: Session) -> RateRead:
    if body.company_id is not None:
        match_active_company(access, body.company_id)
    row = await CurrencyService(session).set_rate(
        body.from_currency,
        body.to_currency,
        body.rate_date,
        body.rate,
        rate_type=body.rate_type,
        company_id=body.company_id,
        source=body.source,
        permissions=access.permissions,
    )
    out = RateRead.model_validate(row)
    await session.commit()
    return out


@router.get("/rates/lookup", response_model=RateLookup)
async def lookup_rate(
    access: View,
    session: Session,
    from_currency: Annotated[str, Query(alias="from", pattern=CURRENCY_PATTERN)],
    to_currency: Annotated[str, Query(alias="to", pattern=CURRENCY_PATTERN)],
    on_date: date,
    rate_type: RateType = "transaction",
    company_id: UUID | None = None,
    amount: Annotated[str | None, Query(pattern=AMOUNT_PATTERN)] = None,
) -> RateLookup:
    if company_id is not None:
        match_active_company(access, company_id)
    else:
        company_id = access.company_id
    service = CurrencyService(session)
    rate = await service.get_rate(from_currency, to_currency, on_date, rate_type, company_id)
    value = Decimal(amount) if amount is not None else None
    converted = (
        await service.convert(value, from_currency, to_currency, on_date, rate_type, company_id)
        if value is not None
        else None
    )
    return RateLookup(
        from_currency=from_currency.upper(),
        to_currency=to_currency.upper(),
        on_date=on_date,
        rate_type=rate_type,
        company_id=company_id,
        rate=rate,
        amount=value,
        converted=converted,
    )
