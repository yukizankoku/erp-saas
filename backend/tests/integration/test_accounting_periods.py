# ruff: noqa: F811
"""Periode akuntansi: tutup, buka kembali, dan larangan posting ke periode tertutup (#424)."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.tenancy.context import DataScope, tenant_context
from app.framework.errors import PeriodLocked, RecordFieldInvalid
from app.modules.accounting.period_service import PeriodService, ensure_period_open
from app.modules.iam.services import ScopeSpec
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_contacts import _branch
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _code, _member, _owner, factory  # noqa: F401
from tests.integration.test_products import _invalid, _marked
from tests.isolation.generated import enable_generated_modules

URL = "/api/v1/accounting/periods"
OCT, NOV = date(2026, 10, 31), date(2026, 11, 30)
NOW = datetime(2026, 12, 15, tzinfo=UTC)


@pytest.fixture
async def ready(admin_engine: AsyncEngine, app: Any, world: World, att_tables: None) -> None:
    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)


class Books:
    """Pemanggil ringkas untuk periode satu perusahaan."""

    def __init__(self, client: httpx.AsyncClient, headers: dict[str, str], company: UUID) -> None:
        self.client, self.headers, self.company = client, headers, str(company)

    async def read(self) -> httpx.Response:
        return await self.client.get(URL, headers=self.headers, params={"company_id": self.company})

    async def post(self, action: str, **values: Any) -> httpx.Response:
        body = {"company_id": self.company} | values
        return await self.client.post(f"{URL}/{action}", headers=self.headers, json=body)


async def test_periods_are_closed_and_reopened_by_month(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, ready: None,
) -> None:  # fmt: skip
    books = Books(client, await _owner(app, client, admin_engine, world), world.company_x)
    first = (await books.read()).json()
    assert (first["locked_until"], first["can_close"], first["can_reopen"]) == (None, True, True)
    assert first["fiscal_year_start_month"] == 1

    closed = await books.post("close", until="2026-10-31", expected=None)
    assert (closed.status_code, closed.json()["locked_until"]) == (200, "2026-10-31")

    # Semua bulan sebelumnya ikut tertutup; hari sesudahnya dan perusahaan lain tetap terbuka.
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as session:
            for day in (date(2020, 1, 1), OCT):
                with pytest.raises(PeriodLocked) as caught:
                    await ensure_period_open(session, world.company_x, day)
                assert caught.value.details == {"locked_until": "2026-10-31"}
            await ensure_period_open(session, world.company_x, OCT + timedelta(days=1))
            await ensure_period_open(session, world.company_y, OCT)

    stale = await books.post("close", until="2026-11-30", expected=None)
    assert _code(stale) == (409, "record.version_conflict")
    middle = await books.post("close", until="2026-11-15", expected="2026-10-31")
    assert _marked(middle) == _invalid("until", "accounting.month_end_required")
    future = await books.post("close", until="2099-12-31", expected="2026-10-31")
    assert _marked(future) == _invalid("until", "accounting.period_not_ended")
    again = await books.post("close", until="2026-10-31", expected="2026-10-31")
    assert _marked(again) == _invalid("until", "accounting.period_already_closed")

    # Membuka kembali butuh alasan yang terbaca, dan hanya mundur.
    for reason in ("  ", "\u200b", "\u2060\ufeff", "\u3164", "...", "Faktur \u202etabmalret"):
        blank = await books.post("reopen", until=None, expected="2026-10-31", reason=reason)
        assert blank.status_code == 422, ascii(reason)
    ahead = await books.post("reopen", until="2026-11-30", expected="2026-10-31", reason="x")
    assert _marked(ahead) == _invalid("until", "accounting.period_not_closed")
    back = await books.post(
        "reopen", until="2026-09-30", expected="2026-10-31", reason="Faktur terlambat"
    )
    assert (back.status_code, back.json()["locked_until"]) == (200, "2026-09-30")
    everything = await books.post("reopen", until=None, expected="2026-09-30", reason="Ulang")
    assert (everything.status_code, everything.json()["locked_until"]) == (200, None)
    sql = (
        "SELECT changes FROM audit_log "
        "WHERE tenant_id = :t AND entity_type = 'accounting_period_locks' ORDER BY id"
    )
    async with admin_engine.connect() as conn:
        rows = await conn.scalars(text(sql), {"t": world.tenant_id})
        changes = [str(row) for row in rows]
    assert len(changes) == 3
    assert "2026-10-31" in changes[0]
    assert "Faktur terlambat" in changes[1]


async def test_changing_a_period_needs_its_permission_and_the_whole_company(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, ready: None,
) -> None:  # fmt: skip
    codes = [f"accounting.period.{a}" for a in ("view", "edit", "configure")]
    close = {"until": "2026-10-31", "expected": None}
    reopen = {"until": None, "expected": "2026-10-31", "reason": "x"}

    async def books(codes: list[str], *scopes: ScopeSpec) -> Books:
        headers = await _member(app, client, admin_engine, world, codes, list(scopes))
        return Books(client, headers, world.company_x)

    everywhere = ScopeSpec(company_id=world.company_x)
    viewer = await books(codes[:1], everywhere)
    seen = (await viewer.read()).json()
    assert (seen["can_close"], seen["can_reopen"]) == (False, False)
    assert (await viewer.post("close", **close)).status_code == 403
    # Menutup dan membuka kembali adalah izin terpisah.
    clerk = await books(codes[:2], everywhere)
    assert (await clerk.post("close", **close)).status_code == 200
    assert (await clerk.post("reopen", **reopen)).status_code == 403

    branch = await _branch(factory, world, world.company_x, "GP")
    local = await books(codes, ScopeSpec(company_id=world.company_x, branch_id=branch))
    seen = (await local.read()).json()
    assert (seen["locked_until"], seen["can_reopen"]) == ("2026-10-31", False)
    assert (await local.post("reopen", **reopen)).status_code == 403
    outside = await books(codes, ScopeSpec(company_id=world.company_y))
    assert (await outside.read()).status_code == 404
    assert (await outside.post("reopen", **reopen)).status_code == 404


async def test_a_month_ends_in_the_time_zone_of_the_company(
    world: World, factory: Factory, ready: None
) -> None:
    before = datetime(2026, 11, 30, 16, 59, tzinfo=UTC)  # 23.59 WIB, 30 November
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as session:
            service = PeriodService(session)
            periods = await service.get(world.company_x, now=before)
            assert periods.closable_until == OCT
            with pytest.raises(RecordFieldInvalid):
                await service.close(world.company_x, NOV, expected=None, now=before)
            after = before + timedelta(minutes=1)
            assert (await service.get(world.company_x, now=after)).closable_until == NOV


async def test_closing_waits_for_postings_that_already_passed(
    world: World, factory: Factory, ready: None
) -> None:
    """Jurnal tidak bisa menyusul masuk ke periode yang baru saja ditutup."""
    company = world.company_x
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as posting, factory() as other, factory() as closing:
            await ensure_period_open(posting, company, NOV)
            await ensure_period_open(other, company, NOV)  # posting lain tidak menunggu
            await other.rollback()
            service = PeriodService(closing)
            waiting = asyncio.create_task(service.close(company, NOV, expected=None, now=NOW))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await posting.commit()
            assert (await waiting).locked_until == NOV
            late = asyncio.create_task(ensure_period_open(other, company, NOV))
            await asyncio.sleep(0.3)
            assert not late.done()  # menunggu penutupan, lalu melihat hasilnya
            await closing.commit()
            with pytest.raises(PeriodLocked):
                await late
