# ruff: noqa: F811
"""Dokumen berbaris hasil generate (`demo.yaml`, ADR 0024) lewat HTTP.

Disalin `scripts/check_generator.sh` ke `backend/tests/integration/` di salinan repo, tempat modul
`demo` baru dibuat. Aturan hitung di bawah mewakili isi `demo/order_service.py` yang ditulis tangan.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import perf_counter
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.tenancy.context import DataScope, tenant_context
from app.framework.recycle import RecycleBinService
from app.framework.resource_registry import resources
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World, build_world
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_numbering import seq_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _owner, factory  # noqa: F401
from tests.isolation.generated import _create, _seed, enable_generated_modules
from tests.isolation.harness import SeedEnv

API = "/api/v1/demo/orders"


async def _price(
    self: object, values: dict[str, Any], lines: list[dict[str, Any]], record: object
) -> None:
    for row in lines:
        row["amount"] = row["quantity"] * row["price"]
    values["total"] = sum((row["amount"] for row in lines), Decimal(0))


class Shop:
    def __init__(self, client: httpx.AsyncClient, env: SeedEnv, headers: Mapping[str, str]) -> None:
        self.client, self.env, self.headers = client, env, dict(headers)
        self.contact: str
        self.product: str

    async def seed(self, key: str, env: SeedEnv | None = None) -> str:
        env = env or self.env
        return str(await _seed(env, lambda s: _create(s, resources.require(key), env)))

    def line(self, quantity: str = "1", price: str = "100", **values: Any) -> dict[str, Any]:
        return {"product_id": self.product, "quantity": quantity, "price": price} | values

    async def create(self, *lines: dict[str, Any], **values: Any) -> httpx.Response:
        body = {
            "company_id": str(self.env.world.company_x),
            "code": uuid4().hex[:12],
            "contact_id": self.contact,
            "channel": "store",
            "lines": list(lines),
        }
        return await self.client.post(API, headers=self.headers, json=body | values)

    async def patch(self, doc: dict[str, Any], **values: Any) -> httpx.Response:
        headers = self.headers | {"If-Match": f'"{doc["version"]}"'}
        return await self.client.patch(f"{API}/{doc['id']}", headers=headers, json=values)

    async def delete(self, doc: dict[str, Any]) -> httpx.Response:
        headers = self.headers | {"If-Match": f'"{doc["version"]}"'}
        return await self.client.delete(f"{API}/{doc['id']}", headers=headers)

    async def submit(self, doc: dict[str, Any]) -> httpx.Response:
        headers = self.headers | {"If-Match": f'"{doc["version"]}"'}
        return await self.client.post(f"{API}/{doc['id']}/submit", headers=headers)

    async def get(self, doc: dict[str, Any]) -> dict[str, Any]:
        r = await self.client.get(f"{API}/{doc['id']}", headers=self.headers)
        assert r.status_code == 200, r.text
        return dict(r.json())

    async def stored_lines(self, doc: dict[str, Any]) -> int:
        sql = text("SELECT count(*) FROM demo_order_lines WHERE order_id = :i")
        async with self.env.admin.connect() as conn:
            return int(await conn.scalar(sql, {"i": UUID(doc["id"])}) or 0)


@pytest.fixture
async def shop(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    factory: Factory,
    att_tables: None,
    seq_tables: None,
    monkeypatch: pytest.MonkeyPatch,
) -> Shop:
    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)
    # Diambil dari registry: modul `demo` tidak ada di repo, jadi tidak diimpor di sini.
    service = resources.require("demo.order").service
    monkeypatch.setattr(service, "prepare_lines", _price)
    owner = await _owner(app, client, admin_engine, world)
    made = Shop(client, SeedEnv(admin_engine, factory, world), owner)
    made.contact = await made.seed("contacts.contact")
    made.product = await made.seed("products.product")
    return made


def _errors(r: httpx.Response) -> list[tuple[str, ...]]:
    return [tuple(e["loc"][1:]) for e in r.json()["errors"]]


def _ok(r: httpx.Response, status: int = 200) -> dict[str, Any]:
    assert r.status_code == status, r.text
    return dict(r.json())


async def test_header_and_lines_are_saved_together(shop: Shop) -> None:
    doc = _ok(await shop.create(shop.line("2"), shop.line("1", "50", note="sisa")), 201)
    first, second = doc["lines"]
    assert (doc["total"], doc["version"]) == ("250.0000", 1)
    assert [first["amount"], second["amount"]] == ["200.0000", "50.0000"]
    assert " — " in first["product_id_label"]
    # Nilai hitungan tidak bisa dikirim klien, di kepala maupun di baris.
    assert _errors(await shop.create(total="1")) == [("total",)]
    assert _errors(await shop.create(shop.line(amount="1"))) == [("lines", "0", "amount")]
    listed = _ok(await shop.client.get(API, headers=shop.headers))
    assert "lines" not in listed["items"][0]

    edited = _ok(await shop.patch(doc, lines=[shop.line("3", id=second["id"])]))
    assert (edited["total"], edited["version"], len(edited["lines"])) == ("300.0000", 2, 1)
    stale = await shop.patch(doc, lines=[])
    assert (stale.status_code, stale.json()["code"]) == (409, "record.version_conflict")
    assert (await shop.patch(edited, lines=None)).status_code == 422
    assert await shop.get(doc) == edited


async def test_numbers_that_do_not_fit_are_refused_per_line(shop: Shop) -> None:
    huge = "9999999999999"  # muat sebagai jumlah dan harga, tetapi hasil kalinya tidak
    r = await shop.create(shop.line(), shop.line("100000000000000000000"))
    assert (r.status_code, _errors(r)) == (422, [("lines", "1", "quantity")])
    r = await shop.create(shop.line(), shop.line(huge, huge))
    assert (r.status_code, r.json()["code"]) == (422, "record.field_invalid")
    assert _errors(r) == [("lines", "1", "amount")]
    assert r.json()["errors"][0]["code"] == "record.number_too_large"
    big = shop.line("1", "9000000000000000")
    r = await shop.create(big, big)  # tiap baris muat, jumlahnya tidak
    assert (r.status_code, _errors(r)) == (422, [("total",)])
    r = await shop.create(deposit="10000000000000000")
    assert (r.status_code, _errors(r)) == (422, [("deposit",)])
    doc = _ok(await shop.create(shop.line()), 201)
    r = await shop.patch(doc, lines=[shop.line(huge, huge, id=doc["lines"][0]["id"])])
    assert (r.status_code, _errors(r)) == (422, [("lines", "0", "amount")])
    assert await shop.get(doc) == doc


async def test_lines_never_cross_tenants_or_documents(shop: Shop) -> None:
    other = SeedEnv(shop.env.admin, shop.env.factory, await build_world(shop.env.admin))
    await enable_generated_modules(other.admin, other.tenant_id, APP_TEST_ROLE)
    foreign = await shop.seed("products.product", other)
    r = await shop.create(shop.line(product_id=foreign))
    assert (r.status_code, _errors(r)) == (422, [("lines", "0", "product_id")])
    assert r.json()["errors"][0]["code"] == "record.reference_invalid"

    mine, theirs = [_ok(await shop.create(shop.line()), 201) for _ in range(2)]
    r = await shop.patch(mine, lines=[shop.line(id=theirs["lines"][0]["id"])])
    assert (r.status_code, r.json()["errors"][0]["code"]) == (422, "record.line_unknown")


async def test_a_document_below_the_minimum_cannot_be_submitted(shop: Shop) -> None:
    empty = _ok(await shop.create(), 201)
    r = await shop.submit(empty)
    assert (r.status_code, r.json()["errors"][0]["code"]) == (422, "record.lines_min")
    filled = _ok(await shop.patch(empty, lines=[shop.line()]))
    sent = _ok(await shop.submit(filled))
    assert sent["approval_status"] != "draft" and len(sent["lines"]) == 1


async def test_metadata_declares_the_lines_and_no_import(shop: Shop) -> None:
    meta = _ok(await shop.client.get("/api/v1/meta/models/demo.order", headers=shop.headers))
    lines = meta["lines"]
    assert (lines["min"], lines["max"], lines["totals"], lines["balanced"]) == (
        1, 200, ["amount"], False,
    )  # fmt: skip
    fields = {f["key"]: f for f in lines["fields"]}
    assert list(fields) == ["product_id", "quantity", "price", "amount", "note"]
    assert fields["product_id"]["ref"]["model"] == "products.product"
    assert fields["product_id"]["required"] and fields["amount"]["readOnly"]
    assert fields["amount"]["labelKey"] == "field.demo.order.lines.amount"
    assert not meta["actions"]["import"] and meta["actions"]["export"]
    r = await shop.client.get(f"{API}/import/template", headers=shop.headers)
    assert r.status_code in (404, 422)  # tanpa rute: "import" terbaca sebagai id


async def test_restore_purge_and_retention_of_200_lines(shop: Shop, factory: Factory) -> None:
    engine = factory.kw["bind"].sync_engine
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    async def measured(label: str, call: Any, status: int = 200) -> httpx.Response:
        statements.clear()
        started = perf_counter()
        r: httpx.Response = await call
        seconds = perf_counter() - started
        assert r.status_code == status, r.text
        print(f"MEASURE {label}: {len(statements)} statements, {seconds * 1000:.0f} ms")
        assert len(statements) < 2000 and seconds < 20
        return r

    async def bin_call(doc: dict[str, Any], action: str) -> httpx.Response:
        url = f"/api/v1/recycle-bin/demo_orders/{doc['id']}"
        if action == "purge":
            return await shop.client.delete(url, headers=shop.headers)
        return await shop.client.post(f"{url}/restore", headers=shop.headers)

    event.listen(engine, "before_cursor_execute", count)
    try:
        body = [shop.line() for _ in range(200)]
        doc = (await measured("create 200", shop.create(*body), 201)).json()
        assert len(doc["lines"]) == 200 and doc["total"] == "20000.0000"
        assert (await shop.create(*body, shop.line())).status_code == 422
        await measured("delete 200", shop.delete(doc), 204)
        await measured("restore 200", bin_call(doc, "restore"))
        restored = await shop.get(doc)
        assert [x["id"] for x in restored["lines"]] == [x["id"] for x in doc["lines"]]
        await measured("delete 200 again", shop.delete(restored), 204)
        await measured("purge 200", bin_call(doc, "purge"), 204)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert await shop.stored_lines(doc) == 0

    # Retensi: baris yang dihapus sendiri dibersihkan, juga dokumen terhapus beserta barisnya.
    kept = _ok(await shop.create(shop.line(), shop.line()), 201)
    kept = _ok(await shop.patch(kept, lines=[shop.line(id=kept["lines"][0]["id"])]))
    gone = _ok(await shop.create(shop.line()), 201)
    assert (await shop.delete(gone)).status_code == 204
    assert (await shop.stored_lines(kept), await shop.stored_lines(gone)) == (2, 1)
    with tenant_context(shop.env.tenant_id, scope=DataScope(all=True)):
        async with factory() as session:
            await RecycleBinService.system(session).purge_expired(
                now=datetime.now(UTC) + timedelta(days=31)
            )
            await session.commit()
    assert (await shop.stored_lines(kept), await shop.stored_lines(gone)) == (1, 0)
    assert (await shop.get(kept))["version"] == kept["version"]
