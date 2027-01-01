# ruff: noqa: F811
"""Purge perusahaan/cabang yang punya pengaturan (#323, CORE-REC-05, ADR 0013 §5)."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.db import Base
from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.custom_fields.models import CustomFieldDefinition
from app.framework.custom_fields.service import CustomFieldService
from app.framework.recycle import run_purge_job
from app.modules.accounting.models import PeriodLock
from app.modules.approval.models import (
    ApprovalFlow,
    ApprovalFlowLevel,
    ApprovalFlowRoute,
    ApprovalFlowVersion,
    ApprovalRequest,
)
from app.modules.contacts.generated.models import Contact
from app.modules.currency.models import ExchangeRate
from app.modules.enablement.models import TenantModule
from app.modules.iam.services import ScopeSpec
from app.modules.numbering.models import NumberSeries, NumberSeriesCounter
from app.modules.org.models import Company
from app.modules.org.services import CompanyService
from tests.integration.iam_helpers import World, add_member
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_iam import app, client, factory, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_recycle_api import API, PURGE, VIEW, _gone, _hdr

COMPANY = ["org.company.view", "org.company.delete"]
SETTINGS = {
    "accounting_period_locks", "approval_flows", "custom_field_definitions", "exchange_rates",
    "iam_membership_scopes", "number_series", "tenant_modules",
}  # fmt: skip
# Juga pengaturan, tetapi barisnya selalu menunjuk akun, dan akun menahan purge perusahaannya.
WITH_ACCOUNT = {"accounting_account_roles"}
NESTED = {
    "approval_flow_levels", "approval_flow_routes", "approval_flow_versions",
    "number_series_counters",
}  # fmt: skip


def test_only_settings_follow_their_company() -> None:
    """Tabel baru yang merujuk company/cabang/gudang menahan purge, kecuali sengaja didaftarkan."""
    parents = {"companies", "branches", "warehouses", *SETTINGS, *WITH_ACCOUNT, *NESTED}
    cascading = {
        table.name
        for table in Base.metadata.tables.values()
        for fk in table.foreign_key_constraints
        if fk.referred_table.name in parents and (fk.ondelete or "").upper() == "CASCADE"
    }
    assert cascading == SETTINGS | WITH_ACCOUNT | NESTED


async def _configure(
    admin: AsyncEngine, world: World, company: UUID, branch: UUID | None = None,
    field: str = "hobby",
) -> tuple[UUID, UUID]:  # fmt: skip
    """Satu baris di tiap tabel pengaturan company; kembalikan (versi alur, jalur)."""
    async with AsyncSession(admin) as session:
        with tenant_context(world.tenant_id, user_id=world.owner_id):

            async def add(row: Any) -> UUID:
                session.add(row)
                await session.flush()
                return row.id  # type: ignore[no-any-return]

            series = await add(
                NumberSeries(
                    company_id=company, branch_id=branch, doc_type="sales.invoice", pattern="{SEQ}"
                )
            )
            await add(NumberSeriesCounter(series_id=series, period_key="-", next_value=7))
            await add(TenantModule(module_key="contacts", company_id=company, enabled=False))
            await add(PeriodLock(company_id=company, locked_until=date(2026, 11, 30)))
            await add(
                ExchangeRate(
                    company_id=company, from_currency="USD", to_currency="IDR",
                    rate_date=date(2026, 12, 1), rate_type="transaction", rate=Decimal("16000"),
                    source="manual",
                )
            )  # fmt: skip
            await add(
                CustomFieldDefinition(
                    company_id=company, model_key="org.company", field_key=field,
                    field_type="text", label={"id": "Hobi", "en": "Hobby"}, personal=True,
                )
            )  # fmt: skip
            flow = await add(
                ApprovalFlow(document_type="contacts.contact", company_id=company, name="Alur")
            )
            version = await add(ApprovalFlowVersion(flow_id=flow, version_no=1, status="published"))
            route = await add(ApprovalFlowRoute(version_id=version, priority=1, name="Jalur"))
            await add(
                ApprovalFlowLevel(
                    route_id=route, level_no=1, name="Satu", approver_type="position",
                    approver_ref="kepala",
                )
            )  # fmt: skip
        await session.commit()
    return version, route


async def _counts(admin: AsyncEngine, world: World, company: UUID) -> dict[str, int]:
    async with admin.connect() as conn:
        return {
            table: await conn.scalar(
                text(f"SELECT count(*) FROM {table} WHERE tenant_id = :t AND company_id = :c"),  # noqa: S608
                {"t": world.tenant_id, "c": company},
            )
            or 0
            for table in sorted(SETTINGS)
        }


async def _delete_company(factory: Factory, world: World, company: UUID) -> None:
    async with factory() as session:
        with tenant_context(world.tenant_id, user_id=world.owner_id, scope=DataScope(all=True)):
            service = CompanyService(session)
            row = await service.get(company)
            row.custom_fields = {"hobby": "RAHASIA"}
            await session.flush()
            await service.soft_delete(company, expected_version=row.version)
            await session.commit()


async def test_company_with_only_settings_is_purged_with_them(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    company, other = world.company_y, world.company_x
    await _configure(admin_engine, world, company)
    await _configure(admin_engine, world, other, world.branch_a, field="other")
    member = [ScopeSpec(company_id=company), ScopeSpec(company_id=other)]
    await add_member(admin_engine, world.tenant_id, permissions=[], scopes=member)
    kept = await _counts(admin_engine, world, other)
    assert set(kept.values()) == {1} == set((await _counts(admin_engine, world, company)).values())

    await _delete_company(factory, world, company)
    h = await _hdr(app, client, admin_engine, world, [VIEW, PURGE, *COMPANY])
    r = await client.delete(f"{API}/companies/{company}", headers=h)
    assert r.status_code == 204, r.text

    assert set((await _counts(admin_engine, world, company)).values()) == {0}
    assert await _counts(admin_engine, world, other) == kept
    async with admin_engine.connect() as conn:
        for table in sorted(NESTED):  # turunan ikut hilang; milik company lain tetap
            left = await conn.scalar(
                text(f"SELECT count(*) FROM {table} WHERE tenant_id = :t"),  # noqa: S608
                {"t": world.tenant_id},
            )
            assert left == 1, table
        rows = (
            await conn.execute(
                text(
                    "SELECT entity_type, entity_id, company_id, details, changes::text AS changes "
                    "FROM audit_log WHERE tenant_id = :t AND action = 'purge'"
                ),
                {"t": world.tenant_id},
            )
        ).all()
    summaries = {r.entity_type: r for r in rows if r.entity_id is None}
    assert set(summaries) == SETTINGS
    assert {r.company_id for r in summaries.values()} == {company}
    expected = {"parent_model": "companies", "parent_id": str(company), "count": 1}
    assert all(r.details == expected for r in summaries.values())
    # Definisi field "hobby" ikut terhapus, tetapi nilainya tetap disamarkan di audit.
    [record] = [r for r in rows if r.entity_id == company]
    assert "hobby" in record.changes and "RAHASIA" not in record.changes


async def test_personal_mark_outlives_the_company_that_set_it(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    """Tanda data pribadi berlaku se-tenant: purge company Y tidak boleh membuka nilai company X."""
    company = world.company_y
    field = {"model_key": "org.company", "field_type": "text", "label": {"id": "A", "en": "A"}}
    async with AsyncSession(admin_engine) as session:
        with tenant_context(world.tenant_id, user_id=world.owner_id):
            session.add_all(
                [
                    CustomFieldDefinition(field_key="hobby", **field),
                    CustomFieldDefinition(field_key="color", **field),
                    CustomFieldDefinition(
                        field_key="hobby", company_id=company, personal=True, **field
                    ),
                    CustomFieldDefinition(field_key="gone", deleted_at=datetime.now(UTC), **field),
                    CustomFieldDefinition(
                        field_key="gone", company_id=company, personal=True, **field
                    ),
                ]
            )
            await session.commit()
    await _delete_company(factory, world, company)
    h = await _hdr(app, client, admin_engine, world, [VIEW, PURGE, *COMPANY])
    r = await client.delete(f"{API}/companies/{company}", headers=h)
    assert r.status_code == 204, r.text
    async with admin_engine.connect() as conn:
        marks = await conn.execute(
            text("SELECT field_key, personal FROM custom_field_definitions WHERE tenant_id = :t"),
            {"t": world.tenant_id},
        )
        assert {(m.field_key, m.personal) for m in marks} == {
            ("hobby", True), ("gone", True), ("color", False),
        }  # fmt: skip


async def test_mark_set_while_the_purge_runs_is_kept(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    company = world.company_y
    field = {"model_key": "org.company", "field_type": "text", "label": {"id": "A", "en": "A"}}
    marked = CustomFieldDefinition(id=uuid7(), field_key="hobby", company_id=company, **field)
    shared = CustomFieldDefinition(id=uuid7(), field_key="hobby", **field)
    marked_id, shared_id = marked.id, shared.id
    async with AsyncSession(admin_engine) as session:
        with tenant_context(world.tenant_id, user_id=world.owner_id):
            session.add_all([marked, shared])
            await session.commit()
    await _delete_company(factory, world, company)
    h = await _hdr(app, client, admin_engine, world, [VIEW, PURGE, *COMPANY])
    waiting = text("SELECT count(*) FROM pg_locks WHERE NOT granted")
    async with AsyncSession(admin_engine) as editor, admin_engine.connect() as watch:
        with tenant_context(world.tenant_id, user_id=world.owner_id):
            await CustomFieldService(editor)._lock("org.company")
            row = await editor.get_one(CustomFieldDefinition, marked_id)
            row.personal = True
            await editor.flush()
        purge = asyncio.create_task(client.delete(f"{API}/companies/{company}", headers=h))
        for _ in range(200):  # sampai purge menunggu perubahan ini
            if await watch.scalar(waiting):
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail("purge tidak menunggu perubahan definisi")
        await editor.commit()
        r = await purge
        assert r.status_code == 204, r.text
    async with admin_engine.connect() as conn:
        assert await conn.scalar(
            text("SELECT personal FROM custom_field_definitions WHERE id = :i"), {"i": shared_id}
        )


@pytest.mark.parametrize("table", ["companies", "branches", "warehouses"])
async def test_database_refuses_to_delete_records_outside_the_recycle_bin(
    admin_engine: AsyncEngine, world: World, table: str
) -> None:
    """Tanpa penjaga ini satu DELETE yang keliru ikut menghapus semua pengaturannya."""
    async with admin_engine.connect() as conn:
        with pytest.raises(IntegrityError, match="not in the recycle bin"):
            await conn.execute(
                text(f"DELETE FROM {table} WHERE tenant_id = :t"),  # noqa: S608
                {"t": world.tenant_id},
            )


async def test_branch_is_purged_with_its_series_and_scopes(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    branch = await _gone(factory, world, "ZS")
    await _configure(admin_engine, world, world.company_x, branch)
    scopes = [ScopeSpec(company_id=world.company_x, branch_id=branch)]
    await add_member(admin_engine, world.tenant_id, permissions=[], scopes=scopes)
    h = await _hdr(
        app, client, admin_engine, world, [VIEW, PURGE, "org.branch.view", "org.branch.delete"]
    )
    r = await client.delete(f"{API}/branches/{branch}", headers=h)
    assert r.status_code == 204, r.text
    left = await _counts(admin_engine, world, world.company_x)
    assert (left["number_series"], left["iam_membership_scopes"]) == (0, 0)
    assert (left["approval_flows"], left["exchange_rates"]) == (1, 1)  # milik company, bukan cabang


@pytest.mark.parametrize("blocker", ["contacts", "approval_requests"])
async def test_documents_and_requests_still_hold_the_company(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, blocker: str,
) -> None:  # fmt: skip
    company = world.company_y
    version, route = await _configure(admin_engine, world, company)
    now = datetime.now(UTC)
    async with AsyncSession(admin_engine) as session:
        with tenant_context(world.tenant_id, user_id=world.owner_id):
            if blocker == "contacts":  # masih di Recycle Bin pun tetap menahan
                session.add(
                    Contact(
                        company_id=company, code="C1", name="PT Satu", kind="customer",
                        deleted_at=now,
                    )
                )  # fmt: skip
            else:
                session.add(
                    ApprovalRequest(
                        document_type="contacts.contact", document_id=uuid7(), company_id=company,
                        flow_version_id=version, route_id=route, status="approved",
                        current_level=1, level_count=1, submitted_by=world.owner_id,
                        submitted_at=now, decided_at=now,
                    )
                )  # fmt: skip
            await session.commit()
    await _delete_company(factory, world, company)
    before = await _counts(admin_engine, world, company)

    h = await _hdr(app, client, admin_engine, world, [VIEW, PURGE, *COMPANY])
    r = await client.delete(f"{API}/companies/{company}", headers=h | {"Accept-Language": "id"})
    body = r.json()
    assert (r.status_code, body["code"]) == (409, "recycle.purge_blocked")
    assert [e["loc"] for e in body["errors"]] == [["used_by", blocker]]
    assert body["errors"][0]["msg"] == "Masih ada data jenis ini yang memakainya."

    # Job harian juga melewatinya, dan tidak ada pengaturan maupun catatan audit yang tersisa.
    with tenant_context(world.tenant_id):
        summary = await run_purge_job(factory, {}, now=now + timedelta(days=400))
    assert summary.purged == (1 if blocker == "contacts" else 0)
    if blocker == "contacts":  # kontaknya lewat retensi, jadi run berikutnya bisa
        with tenant_context(world.tenant_id):
            summary = await run_purge_job(factory, {}, now=now + timedelta(days=400))
        assert summary.purged == 1
        return
    assert await _counts(admin_engine, world, company) == before
    async with admin_engine.connect() as conn:
        assert not await conn.scalar(
            text("SELECT count(*) FROM audit_log WHERE tenant_id = :t AND action = 'purge'"),
            {"t": world.tenant_id},
        )
        assert await conn.scalar(
            text("SELECT count(*) FROM companies WHERE id = :c"), {"c": company}
        )


def test_company_model_is_covered() -> None:
    from app.framework.recycle import settings_of

    assert {fk.table.name for fk in settings_of(Company)} == SETTINGS | WITH_ACCOUNT
