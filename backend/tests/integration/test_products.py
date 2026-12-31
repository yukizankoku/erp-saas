# ruff: noqa: F811
"""Modul Produk: aturan satuan dasar, barcode unik, dan batas angka (#420, ADR 0023)."""

import asyncio
import csv
import io
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.tenancy.context import DataScope, tenant_context
from app.framework.errors import RecordFieldInvalid
from app.modules.products.generated.schemas import ProductCreate, UnitCreate, UnitUpdate
from app.modules.products.product_service import ProductService
from app.modules.products.unit_service import UnitService
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _code, _owner, factory  # noqa: F401
from tests.isolation.generated import enable_generated_modules

API = "/api/v1/products"


@pytest.fixture
async def ready(admin_engine: AsyncEngine, app: Any, world: World, att_tables: None) -> None:
    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)


def _marked(r: httpx.Response) -> tuple[int, str, list[tuple[str, str]]]:
    """Status, kode, dan (field, kode galat field)."""
    body = r.json()
    return r.status_code, body["code"], [(e["loc"][-1], e["code"]) for e in body["errors"]]


def _invalid(field: str, reason: str) -> tuple[int, str, list[tuple[str, str]]]:
    return 422, "record.field_invalid", [(field, reason)]


async def test_units_convert_in_one_step(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None
) -> None:
    owner = await _owner(app, client, admin_engine, world)

    async def create(code: str, **values: Any) -> httpx.Response:
        return await client.post(
            f"{API}/units", headers=owner, json={"code": code, "name": code} | values
        )

    async def change(row: dict[str, Any], **values: Any) -> httpx.Response:
        headers = owner | {"If-Match": f'"{row["version"]}"'}
        return await client.patch(f"{API}/units/{row['id']}", headers=headers, json=values)

    pcs, kg = [(await create(code)).json() for code in ("PCS", "KG")]
    made = await create("LUSIN", base_unit_id=pcs["id"], factor="12")
    assert made.status_code == 201, made.text
    dozen = made.json()
    assert (dozen["base_unit_id"], float(dozen["factor"])) == (pcs["id"], 12)

    # Isi wajib ada persis saat ada satuan dasar, dan harus lebih dari nol.
    assert _marked(await create("A", base_unit_id=pcs["id"])) == _invalid(
        "factor", "products.factor_required"
    )
    assert _marked(await create("A", factor="3")) == _invalid(
        "factor", "products.factor_without_base"
    )
    for factor in ("0", "-1"):
        r = await create("A", base_unit_id=pcs["id"], factor=factor)
        assert r.status_code == 422, r.text
        assert r.json()["errors"][0]["loc"][-1] == "factor"

    # Satu tingkat saja: dasar harus satuan dasar, bukan dirinya sendiri, dan harus ada.
    wrong = _invalid("base_unit_id", "products.base_unit_invalid")
    assert _marked(await create("A", base_unit_id=dozen["id"], factor="2")) == wrong
    assert _marked(await change(kg, base_unit_id=kg["id"], factor="2")) == wrong
    missing = await create("A", base_unit_id=str(uuid4()), factor="2")
    assert _code(missing) == (422, "record.reference_invalid")
    used = _invalid("base_unit_id", "products.unit_is_base")
    assert _marked(await change(pcs, base_unit_id=kg["id"], factor="2")) == used

    # Perubahan biasa tetap boleh; melepas satuan dasar harus sekaligus mengosongkan isi.
    renamed = await change(dozen, name="Lusin")
    assert renamed.status_code == 200, renamed.text
    assert _marked(await change(renamed.json(), base_unit_id=None)) == _invalid(
        "factor", "products.factor_without_base"
    )
    binned = await client.delete(
        f"{API}/units/{dozen['id']}", headers=owner | {"If-Match": f'"{renamed.json()["version"]}"'}
    )
    assert binned.status_code == 204, binned.text
    # Turunannya di Recycle Bin masih bisa dipulihkan, jadi PCS tetap harus satuan dasar.
    assert _marked(await change(pcs, base_unit_id=kg["id"], factor="2")) == used


async def test_two_units_never_become_each_others_base(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, ready: None,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    ids = []
    for code in ("A", "B"):
        r = await client.post(f"{API}/units", headers=owner, json={"code": code, "name": code})
        ids.append(UUID(r.json()["id"]))

    async def link(session: AsyncSession, unit: UUID, base: UUID) -> None:
        data = UnitUpdate.model_validate({"base_unit_id": base, "factor": "2"})
        await UnitService(session).update(unit, data, expected_version=1)

    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as a, factory() as b:
            await link(a, ids[0], ids[1])
            waiting = asyncio.create_task(link(b, ids[1], ids[0]))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await a.commit()
            with pytest.raises(RecordFieldInvalid) as caught:
                await waiting
            await b.rollback()
    assert caught.value.reason == "products.base_unit_invalid"


async def test_stock_is_kept_in_a_base_unit(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, ready: None,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)

    async def unit(code: str, **values: Any) -> str:
        body = {"code": code, "name": code} | values
        r = await client.post(f"{API}/units", headers=owner, json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    pcs, kg = await unit("PCS"), await unit("KG")
    dozen = await unit("LUSIN", base_unit_id=pcs, factor="12")
    body = {"company_id": str(world.company_x), "code": "P1", "name": "P", "kind": "stock"}
    wrong = _invalid("unit_id", "products.stock_unit_invalid")
    r = await client.post(f"{API}/products", headers=owner, json=body | {"unit_id": dozen})
    assert _marked(r) == wrong
    made = await client.post(f"{API}/products", headers=owner, json=body | {"unit_id": kg})
    assert made.status_code == 201, made.text
    product = f"{API}/products/{made.json()['id']}"
    first = owner | {"If-Match": '"1"'}
    assert _marked(await client.patch(product, headers=first, json={"unit_id": dozen})) == wrong

    # Satuan yang dipakai produk tetap satuan dasar, juga selama produknya ada di Recycle Bin.
    link = {"base_unit_id": pcs, "factor": "2"}
    used = _invalid("base_unit_id", "products.unit_is_base")
    assert _marked(await client.patch(f"{API}/units/{kg}", headers=first, json=link)) == used
    assert (await client.delete(product, headers=first)).status_code == 204
    assert _marked(await client.patch(f"{API}/units/{kg}", headers=first, json=link)) == used

    # Produk baru dan perubahan satuannya bersamaan: yang kedua menunggu, lalu ditolak.
    box = UUID(await unit("DUS"))
    data = ProductCreate.model_validate(body | {"unit_id": box})
    change = UnitUpdate.model_validate(link)
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as a, factory() as b, factory() as c:
            await ProductService(a).create(data)
            other = data.model_copy(update={"code": "P2"})
            # Data lain dengan satuan dasar yang sama tidak saling menunggu.
            await ProductService(c).create(other)
            pack = {"code": "PAK", "name": "Pak", "base_unit_id": box, "factor": "6"}
            await UnitService(c).create(UnitCreate.model_validate(pack))
            waiting = asyncio.create_task(UnitService(b).update(box, change, expected_version=1))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await a.commit()
            await c.commit()
            with pytest.raises(RecordFieldInvalid) as caught:
                await waiting
            await b.rollback()
    assert caught.value.reason == "products.unit_is_base"


async def test_renaming_a_unit_waits_only_briefly_for_an_import(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, ready: None,
) -> None:  # fmt: skip
    """Impor memegang satuan dasarnya sampai selesai; permintaan lain tidak boleh ikut tertahan."""
    owner = await _owner(app, client, admin_engine, world)
    made = await client.post(f"{API}/units", headers=owner, json={"code": "PCS", "name": "Pcs"})
    unit = made.json()["id"]
    derived = {"code": "LUSIN", "name": "Lusin", "base_unit_id": unit, "factor": "12"}
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as importing:
            await UnitService(importing).create(UnitCreate.model_validate(derived))
            renamed = await asyncio.wait_for(
                client.patch(
                    f"{API}/units/{unit}", headers=owner | {"If-Match": '"1"'}, json={"name": "P"}
                ),
                timeout=10,
            )
            await importing.rollback()
    assert renamed.status_code == 409


async def test_barcode_is_unique_per_company_and_marks_its_field(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None
) -> None:
    owner = await _owner(app, client, admin_engine, world)
    unit = (
        await client.post(f"{API}/units", headers=owner, json={"code": "PCS", "name": "Pcs"})
    ).json()["id"]

    async def create(code: str, company: UUID = world.company_x, **values: Any) -> httpx.Response:
        body = {"company_id": str(company), "code": code, "name": code, "kind": "stock"}
        return await client.post(
            f"{API}/products", headers=owner, json=body | {"unit_id": unit} | values
        )

    taken = _invalid("barcode", "record.value_taken")
    first = await create("P1", barcode="899100")
    assert first.status_code == 201, first.text
    assert _marked(await create("P2", barcode="899100")) == taken
    second = await create("P2", barcode="899200", sale_price="0")
    assert second.status_code == 201, second.text
    patch = await client.patch(
        f"{API}/products/{second.json()['id']}", headers=owner | {"If-Match": '"1"'},
        json={"barcode": "899100"},
    )  # fmt: skip
    assert _marked(patch) == taken
    # Pesannya tidak memuat nilai yang dikirim; kode ganda tetap 409 seperti modul lain.
    assert "899100" not in patch.text
    assert _code(await create("P1")) == (409, "org.code_conflict")
    # Barcode kosong tidak dianggap kembar, dan company lain punya daftar sendiri.
    for made in (
        await create("P3"), await create("P4"),
        await create("P1", world.company_y, barcode="899100"),
    ):  # fmt: skip
        assert made.status_code == 201, made.text
    blank = await create("P5", barcode="")
    assert blank.status_code == 422
    negative = await create("P5", sale_price="-1")
    assert negative.status_code == 422
    assert negative.json()["errors"][0]["loc"][-1] == "sale_price"

    # Barcode data di Recycle Bin boleh dipakai lagi; memulihkan yang lama lalu ditolak.
    gone = await client.delete(
        f"{API}/products/{first.json()['id']}", headers=owner | {"If-Match": '"1"'}
    )
    assert gone.status_code == 204, gone.text
    assert (await create("P6", barcode="899100")).status_code == 201
    restore = f"/api/v1/recycle-bin/products/{first.json()['id']}/restore"
    assert _code(await client.post(restore, headers=owner)) == (409, "recycle.restore_conflict")


async def test_import_reports_the_column_that_breaks_a_rule(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None
) -> None:
    owner = await _owner(app, client, admin_engine, world)
    for code in ("PCS", "KG"):
        r = await client.post(f"{API}/units", headers=owner, json={"code": code, "name": code})
        assert r.status_code == 201, r.text

    async def post(
        rows: list[list[str]], kind: str = "units", **params: str
    ) -> list[tuple[int, str | None, str]]:
        out = io.StringIO()
        csv.writer(out).writerows(rows)
        r = await client.post(
            f"{API}/{kind}/import", content=out.getvalue().encode(),
            params={"dry_run": "true"} | params,
            headers={"Content-Type": "application/octet-stream"} | owner,
        )  # fmt: skip
        assert r.status_code == 200, r.text
        assert all(i["msg"] for i in r.json()["issues"])
        return [(i["row"], i["column"], i["code"]) for i in r.json()["issues"]]

    head = ["code", "name", "base_unit_id", "factor"]
    assert await post([head, ["LUSIN", "Lusin", "PCS", "12"]]) == []
    found = await post([head, ["A", "A", "PCS", ""], ["B", "B", "", "4"], ["C", "C", "PCS", "0"]])
    assert found == [
        (2, "factor", "products.factor_required"),
        (3, "factor", "products.factor_without_base"),
        (4, "factor", "min"),
    ]

    # Barcode kembar di dalam satu berkas menunjuk kolomnya; baris lain tetap sah.
    head = ["company_id", "code", "name", "kind", "unit_id", "barcode"]
    rows = [["X", f"P{i}", "Produk", "stock", "PCS", barcode] for i, barcode in enumerate("112")]
    async with admin_engine.connect() as conn:
        company = await conn.scalar(
            text("SELECT code FROM companies WHERE id = :i"), {"i": world.company_x}
        )
    for row in rows:
        row[0] = str(company)
    assert await post([head, *rows], "products") == [(3, "barcode", "record.value_taken")]
