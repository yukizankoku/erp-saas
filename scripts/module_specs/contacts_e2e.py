# ruff: noqa: F811
"""Uji modul contoh hasil generate; disalin ke `tests/integration/` pada salinan repo."""

import io
from typing import Any

import httpx
import pytest
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.iam.services import ScopeSpec
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _branch, _code, _member, _owner, factory  # noqa: F401
from tests.isolation.generated import enable_generated_modules

API = "/api/v1/contacts"


@pytest.fixture
async def ready(admin_engine: AsyncEngine, app: Any, world: World) -> None:
    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)


async def test_crud_references_scope_and_files(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    category = await client.post(
        f"{API}/categories", headers=owner, json={"code": "VIP", "name": "Utama"}
    )
    assert category.status_code == 201, category.text
    near = await _branch(factory, world, world.company_x, "GX")
    far = await _branch(factory, world, world.company_y, "GY")
    body = {
        "company_id": str(world.company_x), "code": "C1", "name": "PT Satu", "kind": "customer",
        "category_id": category.json()["id"], "branch_id": str(near),
        "credit_limit": "1500000.5000", "discount": "0.1", "since": "2026-01-02",
    }  # fmt: skip
    created = await client.post(f"{API}/contacts", headers=owner, json=body)
    assert created.status_code == 201, created.text
    record = created.json()
    assert record["credit_limit"] == "1500000.5000"
    assert (record["category_id_label"], record["branch_id_label"]) == ("Utama", "Cabang GX")
    assert record["is_active"] is False

    for change in ({"branch_id": str(far)}, {"category_id": str(world.company_x)}):
        r = await client.post(f"{API}/contacts", headers=owner, json=body | {"code": "C2"} | change)
        assert _code(r) == (422, "record.reference_invalid")
    for bad in ({"credit_limit": 1.5}, {"kind": "other"}, {"name": None}, {"extra": 1}):
        r = await client.post(f"{API}/contacts", headers=owner, json=body | {"code": "C2"} | bad)
        assert r.status_code == 422, bad
    assert (await client.post(f"{API}/contacts", headers=owner, json=body)).status_code == 409

    url, etag = f"{API}/contacts/{record['id']}", {"If-Match": created.headers["etag"]}
    changed = await client.patch(
        url, headers=owner | etag, json={"credit_limit": None, "is_active": True}
    )
    assert changed.status_code == 200, changed.text
    assert (changed.json()["credit_limit"], changed.json()["is_active"]) == (None, True)
    assert (await client.patch(url, headers=owner | etag, json={"name": "X"})).status_code == 409

    # Scope satu cabang: record cabang lain (dan tanpa cabang) tidak terlihat.
    codes = [f"contacts.contact.{a}" for a in ("view", "create", "edit")]
    scopes = [ScopeSpec(company_id=world.company_y, branch_id=far)]
    other = await _member(app, client, admin_engine, world, codes, scopes)
    assert (await client.get(f"{API}/contacts", headers=other)).json()["items"] == []
    assert (await client.get(url, headers=other)).status_code == 404

    out = await client.get(
        f"{API}/contacts/export",
        headers=owner,
        params={"format": "xlsx", "columns": "code,credit_limit"},
    )
    assert out.status_code == 200, out.text
    header = [
        c.value for c in next(load_workbook(io.BytesIO(out.content)).worksheets[0].iter_rows())
    ]
    assert "Batas kredit" in header or "Credit limit" in header
    sheet = "company_id,code,name,kind,category_id,credit_limit\n"
    company = await _company_code(admin_engine, world)
    done = await client.post(
        f"{API}/contacts/import",
        headers=owner | {"Content-Type": "application/octet-stream"},
        params={"dry_run": "false"},
        content=f"{sheet}{company},C1,PT Baru,supplier,VIP,2500.25\n{company},C9,CV,customer,,\n",
    )
    assert done.status_code == 200, done.text
    rows = (await client.get(f"{API}/contacts", headers=owner)).json()["items"]
    assert {(r["code"], r["name"], r["credit_limit"]) for r in rows} == {
        ("C1", "PT Baru", "2500.2500"), ("C9", "CV", None),
    }  # fmt: skip

    latest = (await client.get(url, headers=owner)).headers["etag"]
    assert (await client.delete(url, headers=owner | {"If-Match": latest})).status_code == 204
    assert (await client.get(url, headers=owner)).status_code == 404


async def test_codes_come_from_the_number_series(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    meta = (await client.get("/api/v1/meta/models/contacts.contact", headers=owner)).json()
    (code,) = [f for f in meta["fields"] if f["key"] == "code"]
    assert (code["required"], code["autoNumber"], code["maxLength"]) == (False, True, 64)
    types = await client.get("/api/v1/numbering/doc-types", headers=owner)
    assert types.json() == {"items": ["contacts.contact"]}

    near = await _branch(factory, world, world.company_x, "GX")
    far = await _branch(factory, world, world.company_x, "GZ")
    body = {"company_id": str(world.company_x), "name": "PT Satu", "kind": "customer"}

    async def create(headers: dict[str, str], **changes: Any) -> httpx.Response:
        return await client.post(f"{API}/contacts", headers=headers, json=body | changes)

    assert _code(await create(owner)) == (422, "numbering.series_unavailable")
    for extra in (
        {"pattern": "K-{SEQ:3}"},
        {"pattern": "{BRANCH}-{SEQ:3}", "branch_id": str(near)},
    ):
        made = await client.post(
            "/api/v1/numbering/series", headers=owner,
            json={"company_id": body["company_id"], "doc_type": "contacts.contact"} | extra,
        )  # fmt: skip
        assert made.status_code == 201, made.text

    # Pengguna satu cabang memakai seri company, dan nomor cabang lain yang tak terlihat dilewati.
    codes = [f"contacts.contact.{a}" for a in ("view", "create")]
    scopes = [ScopeSpec(company_id=world.company_x, branch_id=far)]
    other = await _member(app, client, admin_engine, world, codes, scopes)
    assert (await create(owner, code="K-001", branch_id=str(near))).status_code == 201
    assert (await create(other, branch_id=str(far))).json()["code"] == "K-002"
    assert (await create(owner, code=None)).json()["code"] == "K-003"
    assert (await create(owner, branch_id=str(near))).json()["code"] == "GX-001"
    # Gagal validasi tidak menghabiskan nomor; kode manual yang bentrok tetap 409.
    assert (await create(owner, category_id=str(near))).status_code == 422
    assert (await create(owner)).json()["code"] == "K-004"
    assert (await create(owner, code="K-004")).status_code == 409
    # Ditolak scope sebelum nomor diambil; kode yang sama di company lain tidak ikut dilewati.
    assert (await create(other)).status_code == 403
    elsewhere = {"code": "K-005", "company_id": str(world.company_y)}
    assert (await create(owner, **elsewhere)).status_code == 201
    assert (await create(owner)).json()["code"] == "K-005"

    # Seri yang sedang dikunci transaksi lain ditunggu sebentar, lalu 409 yang boleh diulang.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT id FROM number_series WHERE tenant_id = :t FOR UPDATE"),
            {"t": world.tenant_id},
        )
        assert (await create(owner)).status_code == 409
    assert (await create(owner)).json()["code"] == "K-006"


async def _company_code(admin: AsyncEngine, world: World) -> str:
    async with admin.connect() as conn:
        return str(
            await conn.scalar(
                text("SELECT code FROM companies WHERE id = :i"), {"i": world.company_x}
            )
        )
