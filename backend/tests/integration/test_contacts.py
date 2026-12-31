# ruff: noqa: F811
"""Modul contoh Kontak: semua fitur "di setiap menu" bekerja tanpa kode modul (#23, ADR 0021)."""

import asyncio
import io
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.adapters.storage import MemoryStorage, UrlSigner
from app.core.ports.providers import get_storage
from app.core.tenancy.context import DataScope, tenant_context
from app.framework.errors import (
    RecordInUse,
    RecordNotFound,
    RecordReferenceInvalid,
    RestoreParentDeleted,
)
from app.framework.recycle import RecycleBinService
from app.framework.resource_registry import numbered_keys
from app.modules.approval.service import ApprovalService
from app.modules.contacts.category_service import CategoryService
from app.modules.contacts.contact_service import ContactService
from app.modules.contacts.generated.schemas import ContactCreate, ContactUpdate
from app.modules.iam.services import ScopeSpec
from app.modules.org.schemas import BranchCreate
from app.modules.org.services import BranchService, CompanyService
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables, define  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _branch, _code, _member, _owner, factory  # noqa: F401
from tests.integration.test_resource_attachments import attach, names
from tests.isolation.generated import enable_generated_modules

API = "/api/v1/contacts"


@pytest.fixture
async def ready(admin_engine: AsyncEngine, app: Any, world: World, att_tables: None) -> None:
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
    assert record["is_taxable"] is False

    for change in ({"branch_id": str(far)}, {"category_id": str(world.company_x)}):
        r = await client.post(f"{API}/contacts", headers=owner, json=body | {"code": "C2"} | change)
        assert _code(r) == (422, "record.reference_invalid")
    for bad in ({"credit_limit": 1.5}, {"kind": "other"}, {"name": None}, {"extra": 1}):
        r = await client.post(f"{API}/contacts", headers=owner, json=body | {"code": "C2"} | bad)
        assert r.status_code == 422, bad
    assert (await client.post(f"{API}/contacts", headers=owner, json=body)).status_code == 409

    url, etag = f"{API}/contacts/{record['id']}", {"If-Match": created.headers["etag"]}
    changed = await client.patch(
        url, headers=owner | etag, json={"credit_limit": None, "is_taxable": True}
    )
    assert changed.status_code == 200, changed.text
    assert (changed.json()["credit_limit"], changed.json()["is_taxable"]) == (None, True)
    assert (await client.patch(url, headers=owner | etag, json={"name": "X"})).status_code == 409

    # Pengguna di company lain tidak melihat record ini.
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


async def test_one_branch_of_a_company_never_reaches_another(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    own = await _branch(factory, world, world.company_x, "GX")
    far = await _branch(factory, world, world.company_x, "GZ")
    body = {"company_id": str(world.company_x), "name": "PT Satu", "kind": "customer"}
    ids = {}
    for code, branch in (("OWN", str(own)), ("FAR", str(far)), ("NONE", None)):
        made = await client.post(
            f"{API}/contacts", headers=owner, json=body | {"code": code, "branch_id": branch}
        )
        assert made.status_code == 201, made.text
        ids[code] = made.json()["id"]
    actions = ("view", "create", "edit", "delete", "export", "import")
    who = await _member(
        app, client, admin_engine, world,
        [f"contacts.contact.{a}" for a in actions] + ["org.branch.view", "core.audit.view"],
        [ScopeSpec(company_id=world.company_x, branch_id=own)],
    )  # fmt: skip

    listed = (await client.get(f"{API}/contacts", headers=who)).json()["items"]
    assert [r["code"] for r in listed] == ["OWN"]
    out = await client.get(
        f"{API}/contacts/export", headers=who, params={"format": "csv", "columns": "code"}
    )
    assert "OWN" in out.text and "FAR" not in out.text and "NONE" not in out.text

    tag = {"If-Match": '"1"'}
    for code in ("FAR", "NONE"):
        url = f"{API}/contacts/{ids[code]}"
        for answer in (
            await client.get(url, headers=who),
            await client.patch(url, headers=who | tag, json={"name": "X"}),
            await client.delete(url, headers=who | tag),
            await client.post(f"{url}/submit", headers=who | tag),
        ):
            assert answer.status_code == 404, (code, answer.request.method, answer.text)
        trail = await client.get(f"/api/v1/audit/records/contacts/{ids[code]}", headers=who)
        assert trail.status_code == 404 or trail.json()["items"] == []
    # Record sendiri tidak bisa dipindah ke cabang lain, dan yang baru tidak bisa dibuat di sana.
    for branch in (str(far), None):
        moved = await client.patch(
            f"{API}/contacts/{ids['OWN']}", headers=who | tag, json={"branch_id": branch}
        )
        assert moved.status_code in (403, 422), moved.text
        fresh = await client.post(
            f"{API}/contacts", headers=who, json=body | {"code": "NEW", "branch_id": branch}
        )
        assert fresh.status_code in (403, 422), fresh.text
    company = await _company_code(admin_engine, world)
    sent = await client.post(
        f"{API}/contacts/import",
        headers=who | {"Content-Type": "application/octet-stream"},
        params={"dry_run": "false"},
        content=f"company_id,code,name,kind,branch_id\n{company},NEW,PT,customer,GZ\n",
    )
    assert sent.status_code != 200 or sent.json()["created"] == 0, sent.text
    codes = {
        r["code"] for r in (await client.get(f"{API}/contacts", headers=owner)).json()["items"]
    }
    assert codes == {"OWN", "FAR", "NONE"}


async def test_personal_data_never_reaches_the_audit_log(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> None:  # fmt: skip
    """`personal: true`: log audit tidak bisa dihapus, jadi hanya mencatat bahwa isinya berubah."""
    owner = await _owner(app, client, admin_engine, world)
    personal = {
        "email": "rahasia@contoh.test", "phone": "+62811000111",
        "address": "Jalan Rahasia 1", "notes": "Catatan rahasia",
    }  # fmt: skip
    body = {"company_id": str(world.company_x), "code": "C1", "name": "PT Satu", "kind": "customer"}
    made = await client.post(f"{API}/contacts", headers=owner, json=body | personal)
    assert made.status_code == 201, made.text
    assert {k: made.json()[k] for k in personal} == personal
    url = f"{API}/contacts/{made.json()['id']}"

    # Tetap bisa diekspor, dan nomor telepon kembali utuh saat berkasnya diimpor.
    columns = "company_id,code,name,kind,phone,email"
    out = await client.get(
        f"{API}/contacts/export", headers=owner, params={"format": "csv", "columns": columns}
    )
    assert "rahasia@contoh.test" in out.text
    back = await client.post(
        f"{API}/contacts/import",
        headers=owner | {"Content-Type": "application/octet-stream"},
        params={"dry_run": "false"},
        content=out.content,
    )
    assert back.status_code == 200, back.text
    latest = await client.get(url, headers=owner)
    assert latest.json()["phone"] == "+62811000111"

    changed = await client.patch(
        url,
        headers=owner | {"If-Match": latest.headers["etag"]},
        json={"email": "baru@contoh.test"},
    )
    tag = {"If-Match": changed.headers["etag"]}
    assert (await client.delete(url, headers=owner | tag)).status_code == 204
    purged = await client.delete(f"/api/v1/recycle-bin/contacts/{made.json()['id']}", headers=owner)
    assert purged.status_code == 204, purged.text
    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text("SELECT action, changes::text FROM audit_log WHERE entity_id = :i"),
                {"i": made.json()["id"]},
            )
        ).all()
    assert {"create", "update", "delete", "purge"} <= {r[0] for r in rows}
    for action, changes in rows:
        for value in (*personal.values(), "baru@contoh.test"):
            assert value not in changes, (action, changes)
    assert any("[redacted]" in r[1] for r in rows if r[0] == "update")


async def test_codes_come_from_the_number_series(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    meta = (await client.get("/api/v1/meta/models/contacts.contact", headers=owner)).json()
    (code,) = [f for f in meta["fields"] if f["key"] == "code"]
    assert (code["required"], code["autoNumber"], code["maxLength"]) == (False, True, 64)
    types = await client.get("/api/v1/numbering/doc-types", headers=owner)
    assert types.json() == {"items": numbered_keys()}  # Owner melihat semuanya
    assert "contacts.contact" in types.json()["items"]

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


async def test_a_record_is_submitted_approved_and_reopened_by_a_change(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    boss_id, email, _, role = await add_member(
        admin_engine, world.tenant_id, scope_all=True,
        permissions=["core.approval.view", "core.approval.approve", "contacts.contact.view"],
    )  # fmt: skip
    boss = await tenant_headers(app, client, boss_id, email, world.tenant_id)
    types = await client.get("/api/v1/approval/document-types", headers=boss)
    assert types.json() == {"items": ["contacts.contact"]}
    meta = (await client.get("/api/v1/meta/models/contacts.contact", headers=owner)).json()
    assert meta["workflow"]["field"] == "approval_status"
    assert [(a["key"], a["from"], a["endpoint"]) for a in meta["workflow"]["actions"]] == [
        ("submit", ["draft", "returned"], "submit")
    ]
    assert {"key": "approval"} in meta["panels"]

    async def call(
        method: str, url: str, etag: str | None = None, who: dict[str, str] = owner, **kw: Any
    ) -> httpx.Response:
        headers = who | ({"If-Match": etag} if etag else {})
        return await client.request(method, url, headers=headers, **kw)

    near = await _branch(factory, world, world.company_x, "GX")
    body = {"company_id": str(world.company_x), "code": "C1", "name": "PT Satu"}
    body |= {"kind": "customer", "credit_limit": "60000000", "branch_id": str(near)}
    given = await call("POST", f"{API}/contacts", json=body | {"approval_status": "approved"})
    assert given.status_code == 422  # status hanya milik engine
    made = await call("POST", f"{API}/contacts", json=body)
    assert (made.status_code, made.json()["approval_status"]) == (201, "draft")
    url, submit = (f"{API}/contacts/{made.json()['id']}{s}" for s in ("", "/submit"))
    tag = made.headers["etag"]

    # Tanpa alur: langsung disetujui. Persetujuan gugur begitu isinya berubah, bukan sebelumnya.
    done = await call("POST", submit, tag)
    assert (done.status_code, done.json()["approval_status"]) == (200, "approved")
    assert _code(await call("POST", submit, done.headers["etag"])) == (
        409, "approval.not_submittable",
    )  # fmt: skip
    same = await call("PATCH", url, done.headers["etag"], json={"name": "PT Satu"})
    assert same.json()["approval_status"] == "approved"
    edited = await call("PATCH", url, same.headers["etag"], json={"name": "PT Dua"})
    assert (edited.status_code, edited.json()["approval_status"]) == (200, "draft")
    assert edited.json()["version"] == same.json()["version"] + 1
    tag = edited.headers["etag"]

    flows = "/api/v1/approval"
    flow = await call(
        "POST", f"{flows}/flows", json={"document_type": "contacts.contact", "name": "Kredit"}
    )
    version = await call("POST", f"{flows}/flows/{flow.json()['id']}/versions")
    big = {"field": "amount", "op": "gt", "value": "50000000"}
    for name, extra in (("Besar", {"priority": 1, "condition": big}), ("Biasa", {"priority": 9})):
        route = await call(
            "POST", f"{flows}/versions/{version.json()['id']}/routes", json={"name": name} | extra
        )
        level = {"level_no": 1, "name": "Atasan", "approver_type": "role", "role_id": str(role)}
        added = await call("POST", f"{flows}/routes/{route.json()['id']}/levels", json=level)
        assert added.status_code == 201, added.text
    published = await call("POST", f"{flows}/versions/{version.json()['id']}/publish")
    assert published.status_code == 200, published.text

    # Izin, scope, dan versi diperiksa sebelum engine; yang diajukan = versi yang dilihat.
    assert (await call("POST", submit, tag, boss)).status_code == 403
    codes = [f"contacts.contact.{a}" for a in ("view", "edit")]
    scopes = [ScopeSpec(company_id=world.company_y)]
    outsider = await _member(app, client, admin_engine, world, codes, scopes)
    assert (await call("POST", submit, tag, outsider)).status_code == 404
    assert (await call("POST", submit)).status_code == 428
    assert _code(await call("POST", submit, '"1"')) == (409, "record.version_conflict")
    sent = await call("POST", submit, tag)
    assert (sent.status_code, sent.json()["approval_status"]) == (200, "pending")
    tag = sent.headers["etag"]
    again = await call("POST", submit, tag)
    assert (again.status_code, again.headers["etag"]) == (200, tag)
    for method, kw in (("PATCH", {"json": {"name": "X"}}), ("DELETE", {})):
        assert _code(await call(method, url, tag, **kw)) == (409, "record.approval_pending")

    (item,) = (await call("GET", f"{flows}/inbox", who=boss)).json()["items"]
    assert (item["document_label"], item["link"]) == (
        "C1", f"/contacts/contacts?id={made.json()['id']}&company={made.json()['company_id']}",
    )  # fmt: skip
    approve = f"{flows}/requests/{item['id']}/approve"
    keyed = boss | {"Idempotency-Key": str(uuid4())}
    approved = await call("POST", approve, who=keyed, json={"expected_level": 1})
    assert approved.json()["document_status"] == "approved", approved.text
    query = {"filter[approval_status][eq]": "approved"}
    assert len((await call("GET", f"{API}/contacts", params=query)).json()["items"]) == 1

    # Impor adalah perubahan pengguna juga.
    company = await _company_code(admin_engine, world)
    imported = await client.post(
        f"{API}/contacts/import",
        headers=owner | {"Content-Type": "application/octet-stream"},
        params={"dry_run": "false"},
        content=f"company_id,code,credit_limit\n{company},C1,90000000\n",
    )
    assert imported.status_code == 200, imported.text
    after = (await call("GET", url)).json()
    assert (after["credit_limit"], after["approval_status"]) == ("90000000.0000", "draft")
    replay = await call("POST", approve, who=keyed, json={"expected_level": 1})
    assert (replay.json()["replayed"], replay.json()["document_status"]) == (True, "draft")


async def test_a_request_follows_the_module_switch_of_its_own_company(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None
) -> None:
    """Tanpa company aktif (#358), modul dinilai di company dokumennya, bukan di semua company."""
    owner = await _owner(app, client, admin_engine, world)
    boss_id, email, _, role = await add_member(
        admin_engine, world.tenant_id, scope_all=True,
        permissions=["core.approval.view", "core.approval.approve"],
    )  # fmt: skip
    boss = await tenant_headers(app, client, boss_id, email, world.tenant_id)
    perms = ["core.approval.view", "contacts.contact.view"]
    viewer = await _member(app, client, admin_engine, world, perms)
    flows = "/api/v1/approval"

    async def post(url: str, who: dict[str, str] = owner, **json: Any) -> httpx.Response:
        r = await client.post(url, headers=who, json=json)
        assert r.status_code < 300, r.text
        return r

    flow = await post(f"{flows}/flows", document_type="contacts.contact", name="Kredit")
    version = (await post(f"{flows}/flows/{flow.json()['id']}/versions")).json()["id"]
    route = (await post(f"{flows}/versions/{version}/routes", name="U", priority=1)).json()["id"]
    level = {"level_no": 1, "name": "Atasan", "approver_type": "role", "role_id": str(role)}
    await post(f"{flows}/routes/{route}/levels", **level)
    await post(f"{flows}/versions/{version}/publish")
    urls = []
    for company in (world.company_x, world.company_y):
        body = {"company_id": str(company), "code": "C1", "name": "PT Satu", "kind": "customer"}
        made = await post(f"{API}/contacts", **body)
        sent = f"{API}/contacts/{made.json()['id']}/submit"
        await post(sent, owner | {"If-Match": made.headers["etag"]})
        (item,) = (await client.get(f"{flows}/inbox", headers=boss)).json()["items"]
        urls.append(f"{flows}/requests/{item['id']}")
        await post(f"{urls[-1]}/approve", boss, expected_level=1)

    async def seen() -> list[int]:
        return [(await client.get(u, headers=viewer)).status_code for u in urls]

    assert await seen() == [200, 200]
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenant_modules (id, tenant_id, company_id, module_key, enabled)"
                " VALUES (gen_random_uuid(), :t, :c, 'contacts', false)"
            ),
            {"t": world.tenant_id, "c": world.company_y},
        )
    assert await seen() == [200, 404]


async def test_submit_guards_races_module_rules_and_notifications(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    boss_id, email, _, role = await add_member(
        admin_engine, world.tenant_id, scope_all=True,
        permissions=["core.approval.approve", "contacts.contact.view"],
    )  # fmt: skip
    boss = await tenant_headers(app, client, boss_id, email, world.tenant_id)

    async def post(url: str, **json: Any) -> httpx.Response:
        return await client.post(url, headers=owner, json=json)

    flows = "/api/v1/approval"
    flow = await post(f"{flows}/flows", document_type="contacts.contact", name="Kredit")
    version = await post(f"{flows}/flows/{flow.json()['id']}/versions")
    route = await post(f"{flows}/versions/{version.json()['id']}/routes", name="Umum", priority=1)
    level = {"level_no": 1, "name": "Atasan", "approver_type": "role", "role_id": str(role)}
    assert (await post(f"{flows}/routes/{route.json()['id']}/levels", **level)).status_code == 201
    assert (await post(f"{flows}/versions/{version.json()['id']}/publish")).status_code == 200

    async def contact(code: str) -> str:
        body = {"company_id": str(world.company_x), "code": code, "name": "PT Satu"}
        made = await post(f"{API}/contacts", kind="customer", **body)
        assert made.status_code == 201, made.text
        return str(made.json()["id"])

    async def submit(record: str, tag: int = 1) -> httpx.Response:
        url, etag = f"{API}/contacts/{record}/submit", f'"{tag}"'
        return await client.post(url, headers=owner | {"If-Match": etag})

    first = await contact("C1")
    # Perubahan yang sedang berjalan ditunggu, lalu pengajuan versi lama ditolak.
    row = {"i": first}
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE contacts SET name = 'PT Lain', version = version + 1 WHERE id = :i"), row
        )
        waiting = asyncio.create_task(submit(first))
        await asyncio.sleep(0.4)
        assert not waiting.done()
    assert _code(await waiting) == (409, "record.version_conflict")
    # Yang terlalu lama ditunggu menjadi 409; baris yang hanya dirujuk (FK) tidak menahan.
    async with admin_engine.begin() as conn:
        await conn.execute(text("SELECT 1 FROM contacts WHERE id = :i FOR UPDATE"), row)
        assert (await submit(first, 2)).status_code == 409
    async with admin_engine.begin() as conn:
        await conn.execute(text("SELECT 1 FROM contacts WHERE id = :i FOR KEY SHARE"), row)
        sent = await submit(first, 2)
    assert (sent.status_code, sent.json()["approval_status"]) == (200, "pending")
    (note,) = (await client.get("/api/v1/notifications", headers=boss)).json()["items"]
    assert note["event_type"] == "approval.requested"
    assert "C1 (Kontak)" in note["body"]
    english = await client.get("/api/v1/notifications", headers=boss | {"Accept-Language": "en"})
    assert "C1 (Contact)" in english.json()["items"][0]["body"]

    # Aturan modul menolak sebelum status berubah; notifikasi yang gagal tidak membatalkan.
    second = await contact("C2")

    async def refuse(self: object, record: object) -> None:
        raise RecordNotFound()

    async def broken(self: object, outcome: object) -> None:
        raise RuntimeError("down")

    with monkeypatch.context() as patch:
        patch.setattr("app.modules.contacts.contact_service.ContactService.before_submit", refuse)
        assert (await submit(second)).status_code == 404
    kept = (await client.get(f"{API}/contacts/{second}", headers=owner)).json()
    assert (kept["version"], kept["approval_status"]) == (1, "draft")
    monkeypatch.setattr(ApprovalService, "dispatch", broken)
    assert (await submit(second)).json()["approval_status"] == "pending"


async def test_attachments_follow_the_approval_and_the_module(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    storage = MemoryStorage(UrlSigner("test-secret-not-real-0123456789abcdef"))
    app.dependency_overrides[get_storage] = lambda: storage
    owner = await _owner(app, client, admin_engine, world)
    body = {"company_id": str(world.company_x), "code": "C1", "name": "PT Satu"}
    made = await client.post(f"{API}/contacts", headers=owner, json=body | {"kind": "customer"})
    record = made.json()["id"]

    async def put() -> httpx.Response:
        return await attach(client, storage, world.tenant_id, owner, "contacts.contact", record)

    async def listed() -> Any:
        return await names(client, owner, "contacts.contact", record)

    async def status(value: str) -> None:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE contacts SET approval_status = :s WHERE id = :i"),
                {"s": value, "i": record},
            )

    # Konfirmasi yang sedang berjalan menahan pengajuan, jadi berkas tidak menyusul diam-diam.
    reading, resume = asyncio.Event(), asyncio.Event()
    read = storage.get

    async def slow(key: str, **kw: Any) -> bytes:
        reading.set()
        await resume.wait()
        return await read(key, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "get", slow)
        confirming = asyncio.create_task(put())
        await reading.wait()
        submitting = asyncio.create_task(
            client.post(f"{API}/contacts/{record}/submit", headers=owner | {"If-Match": '"1"'})
        )
        await asyncio.sleep(0.4)
        assert not submitting.done()
        resume.set()
    assert (await confirming).status_code == 200
    assert (await submitting).json()["approval_status"] == "approved"  # tanpa alur
    assert await listed() == ["kontrak.pdf"]

    await status("pending")  # penyetuju menilai berkas yang sama dengan pengaju
    assert _code(await put()) == (409, "record.approval_pending")
    assert await listed() == ["kontrak.pdf"]
    await status("approved")
    assert (await put()).status_code == 200
    after = (await client.get(f"{API}/contacts/{record}", headers=owner)).json()
    assert (after["approval_status"], after["version"]) == ("approved", 2)  # versi dari pengajuan

    async def history(who: dict[str, str]) -> int:
        query = {"document_type": "contacts.contact", "document_id": record}
        url = "/api/v1/approval/history"
        return (await client.get(url, headers=who, params=query)).status_code

    clerk = await _member(app, client, admin_engine, world, ["core.approval.view"])
    assert (await history(owner), await history(clerk)) == (200, 403)  # tanpa izin lihat kontak

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tenant_modules SET enabled = false WHERE tenant_id = :t"),
            {"t": world.tenant_id},
        )
    assert (await listed()).status_code == 404
    assert (await put()).status_code == 404
    assert await history(owner) == 403


async def test_custom_fields_history_and_recycle_bin(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> None:  # fmt: skip
    model = "contacts.contact"
    await define(factory, world.tenant_id, "npwp", model_key=model, required=True, filterable=True)
    await define(factory, world.tenant_id, "secret", model_key=model, visible_role_ids=[])
    storage = MemoryStorage(UrlSigner("test-secret-not-real-0123456789abcdef"))
    app.dependency_overrides[get_storage] = lambda: storage
    owner = await _owner(app, client, admin_engine, world)
    actions = ("view", "create", "edit", "delete", "export")
    perms = [f"contacts.contact.{a}" for a in actions]
    perms += ["core.audit.view", "core.recycle.view", "core.recycle.restore"]
    perms += ["core.attachments.view", "core.attachments.create"]
    who = await _member(app, client, admin_engine, world, perms)

    meta = (await client.get(f"/api/v1/meta/models/{model}", headers=who)).json()
    assert [f["key"] for f in meta["fields"] if f["key"].startswith("cf.")] == ["cf.npwp"]
    assert {p["key"] for p in meta["panels"]} == {"audit", "attachments"}

    body = {"company_id": str(world.company_x), "code": "C1", "name": "PT Satu"}
    body |= {"kind": "customer"}
    bare = await client.post(f"{API}/contacts", headers=who, json=body)
    assert bare.status_code == 422, bare.text
    made = await client.post(
        f"{API}/contacts", headers=who, json=body | {"custom_fields": {"npwp": "01.234"}}
    )
    assert made.status_code == 201, made.text
    url = f"{API}/contacts/{made.json()['id']}"
    assert made.json()["custom_fields"] == {"npwp": "01.234"}
    found = await client.get(
        f"{API}/contacts", headers=who, params={"filter[cf.npwp][eq]": "01.234"}
    )
    assert [r["code"] for r in found.json()["items"]] == ["C1"]

    # Field kustom adalah isi yang disetujui juga; field tersembunyi tidak hilang saat disimpan.
    hidden = {"npwp": "01.234", "secret": "x"}
    tag = {"If-Match": made.headers["etag"]}
    filled = await client.patch(url, headers=owner | tag, json={"custom_fields": hidden})
    assert filled.status_code == 200, filled.text
    done = await client.post(f"{url}/submit", headers=owner | {"If-Match": filled.headers["etag"]})
    assert done.json()["approval_status"] == "approved", done.text
    changed = await client.patch(
        url, headers=who | {"If-Match": done.headers["etag"]},
        json={"custom_fields": {"npwp": "99.999"}},
    )  # fmt: skip
    assert changed.status_code == 200, changed.text
    assert changed.json()["approval_status"] == "draft"
    full = (await client.get(url, headers=owner)).json()["custom_fields"]
    assert full == {"npwp": "99.999", "secret": "x"}

    entity = meta["endpoints"]["audit_entity_type"]
    events = await client.get(
        f"/api/v1/audit/records/{entity}/{made.json()['id']}",
        headers=who,
    )
    assert events.status_code == 200, events.text
    assert {"create", "update"} <= {e["action"] for e in events.json()["items"]}

    record = made.json()["id"]
    sent = await attach(client, storage, world.tenant_id, who, model, record)
    assert sent.status_code == 200, sent.text
    tag = {"If-Match": changed.headers["etag"]}
    assert (await client.delete(url, headers=who | tag)).status_code == 204
    assert (await names(client, who, model, record)).status_code == 404
    bin_url = "/api/v1/recycle-bin"
    listing = (await client.get(bin_url, headers=who, params={"model": entity})).json()
    (item,), viewable = listing["items"], listing["models"]
    assert viewable == [entity]  # kategori kontak dan cabang butuh izin lihatnya sendiri
    assert (item["model"], item["id"]) == (entity, record)
    back = await client.post(f"{bin_url}/{entity}/{record}/restore", headers=who)
    assert back.status_code == 200, back.text
    again = (await client.get(url, headers=who)).json()
    assert (again["code"], again["custom_fields"]) == ("C1", {"npwp": "99.999"})
    assert await names(client, who, model, record) == ["kontrak.pdf"]


def _users(response: httpx.Response) -> list[str]:
    assert _code(response) == (409, "record.in_use"), response.text
    return [e["loc"][-1] for e in response.json()["errors"]]


async def test_a_record_in_use_cannot_be_deleted(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> None:  # fmt: skip
    """#320: aturan umum dari registry sumber daya, tanpa kode di modul Kontak maupun org."""
    owner = await _owner(app, client, admin_engine, world)
    org = "/api/v1/org"
    company = await client.post(
        f"{org}/companies", headers=owner, json={"code": "TUTUP", "legal_name": "PT Tutup"}
    )
    company_id = company.json()["id"]
    branch = await _branch(factory, world, UUID(company_id), "GX")
    category = await client.post(
        f"{API}/categories", headers=owner, json={"code": "V", "name": "V"}
    )
    contact = await client.post(
        f"{API}/contacts", headers=owner,
        json={
            "company_id": company_id, "code": "C1", "name": "PT", "kind": "customer",
            "category_id": category.json()["id"], "branch_id": str(branch),
        },
    )  # fmt: skip
    assert contact.status_code == 201, contact.text
    category_url = f"{API}/categories/{category.json()['id']}"
    company_url, branch_url = f"{org}/companies/{company_id}", f"{org}/branches/{branch}"

    async def remove(url: str, **headers: str) -> httpx.Response:
        tag = (await client.get(url, headers=owner)).headers["etag"]
        return await client.delete(url, headers=owner | headers | {"If-Match": tag})

    assert _users(await remove(category_url)) == ["contacts"]
    # Company aktif lain, atau pengguna yang tidak melihat kontaknya: jawabannya sama.
    assert _users(await remove(category_url, **{"X-Company-Id": str(world.company_y)})) == [
        "contacts"
    ]
    who = await _member(
        app, client, admin_engine, world,
        ["contacts.category.view", "contacts.category.delete"],
        [ScopeSpec(company_id=world.company_y)],
    )  # fmt: skip
    tag = {"If-Match": category.headers["etag"]}
    assert _users(await client.delete(category_url, headers=who | tag)) == ["contacts"]
    assert _users(await remove(branch_url)) == ["contacts"]
    assert _users(await remove(company_url)) == ["branches", "contacts"]

    contact_url = f"{API}/contacts/{contact.json()['id']}"
    assert (await remove(contact_url)).status_code == 204
    for url in (category_url, branch_url, company_url):
        gone = await remove(url)
        assert gone.status_code == 204, (url, gone.text)
    # Kontak di Recycle Bin tidak bisa kembali sebelum yang dirujuknya kembali.
    bin_url = f"/api/v1/recycle-bin/contacts/{contact.json()['id']}/restore"
    assert (await client.post(bin_url, headers=owner)).status_code == 409


@pytest.mark.parametrize("first", ["writer", "deleter"])
@pytest.mark.parametrize("how", ["create", "change", "restore", "branch"])
async def test_deleting_and_referencing_at_the_same_time(
    how: str, first: str, app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine,
    world: World, factory: Factory, ready: None,
) -> None:  # fmt: skip
    """Yang kedua menunggu yang pertama, lalu ditolak: tidak pernah ada rujukan ke data terhapus."""
    owner = await _owner(app, client, admin_engine, world)

    async def post(url: str, **json: Any) -> UUID:
        made = await client.post(url, headers=owner, json=json)
        assert made.status_code == 201, made.text
        return UUID(made.json()["id"])

    company = await post("/api/v1/org/companies", code="TUTUP", legal_name="PT Tutup")
    category = await post(f"{API}/categories", code="V", name="V")
    linked = {"category_id": str(category)} if how == "restore" else {}
    contact = await post(
        f"{API}/contacts", company_id=str(world.company_x), code="C1", name="PT",
        kind="customer", **linked,
    )  # fmt: skip
    if how == "restore":
        gone = await client.delete(f"{API}/contacts/{contact}", headers=owner | {"If-Match": '"1"'})
        assert gone.status_code == 204, gone.text

    async def write(session: AsyncSession) -> None:
        contacts = ContactService(session)
        if how == "create":
            data = {"company_id": world.company_x, "code": "C2", "name": "PT", "kind": "customer"}
            await contacts.create(ContactCreate.model_validate(data | {"category_id": category}))
        elif how == "change":
            await contacts.update(contact, ContactUpdate(category_id=category), expected_version=1)
        elif how == "restore":
            codes = ("core.recycle.restore", "contacts.contact.delete")
            await RecycleBinService(session, permissions=codes).restore("contacts", contact)
        else:
            branch = BranchCreate(company_id=company, code="B1", name="B")
            await BranchService(session).create(branch)

    async def delete(session: AsyncSession) -> None:
        if how == "branch":
            await CompanyService(session).soft_delete(company, expected_version=1)
        else:
            await CategoryService(session).soft_delete(category, expected_version=1)

    one, two = (write, delete) if first == "writer" else (delete, write)
    lost = RestoreParentDeleted if how == "restore" else RecordReferenceInvalid
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as a, factory() as b:
            await one(a)
            waiting = asyncio.create_task(two(b))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await a.commit()
            with pytest.raises(RecordInUse if first == "writer" else lost):
                await waiting
            await b.rollback()


async def test_a_reference_waits_only_briefly_for_a_deletion(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    made = await client.post(f"{API}/categories", headers=owner, json={"code": "V", "name": "V"})
    body = {"company_id": str(world.company_x), "code": "C1", "name": "PT", "kind": "customer"}
    body |= {"category_id": made.json()["id"]}
    async with admin_engine.begin() as conn:
        lock = text("SELECT 1 FROM contacts_categories WHERE id = :i FOR UPDATE")
        await conn.execute(lock, {"i": made.json()["id"]})
        blocked = await client.post(f"{API}/contacts", headers=owner, json=body)
    assert blocked.status_code == 409, blocked.text  # 3 detik, bukan sampai permintaan habis waktu


async def _company_code(admin: AsyncEngine, world: World) -> str:
    async with admin.connect() as conn:
        return str(
            await conn.scalar(
                text("SELECT code FROM companies WHERE id = :i"), {"i": world.company_x}
            )
        )
