# ruff: noqa: F811
"""Satuan dan barcode per produk (#421, MD-03): satuan sejenis, konversi, dan barcode lintas
tabel, termasuk saat dipulihkan dan saat dua transaksi bersamaan."""

import asyncio
from collections.abc import Awaitable
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest
from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.tenancy.context import DataScope, tenant_context
from app.framework.errors import RecordFieldInvalid
from app.modules.products.conversion import BarcodeMatch, UnitConversion
from app.modules.products.generated.schemas import (
    ProductCreate,
    ProductUnitCreate,
    ProductUpdate,
    UnitUpdate,
)
from app.modules.products.product_service import ProductService
from app.modules.products.product_unit_service import ProductUnitService
from app.modules.products.unit_service import UnitService
from tests.integration.iam_helpers import World
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_audit_migration import _config, _exists, clean_db  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _code, _owner, factory  # noqa: F401
from tests.integration.test_products import API, _invalid, _marked, ready  # noqa: F401

FIRST = {"If-Match": '"1"'}


class Shop:
    """Data uji lewat API: PCS dan KG satuan dasar; LUSIN (12 pcs) dan DUS (24 pcs) turunan."""

    def __init__(self, client: httpx.AsyncClient, owner: dict[str, str], world: World) -> None:
        self.client, self.owner, self.world = client, owner, world
        self.units: dict[str, str] = {}
        self.made = 0

    async def post(self, path: str, /, **body: Any) -> httpx.Response:
        return await self.client.post(f"{API}/{path}", headers=self.owner, json=body)

    async def unit(self, code: str, base: str | None = None, factor: str | None = None) -> str:
        link = {} if base is None else {"base_unit_id": self.units[base], "factor": factor}
        r = await self.post("units", code=code, name=code, **link)
        assert r.status_code == 201, r.text
        self.units[code] = r.json()["id"]
        return self.units[code]

    async def product(self, company: UUID | None = None, **values: Any) -> httpx.Response:
        self.made += 1
        body = {"code": f"P{self.made}", "name": "P", "kind": "stock"}
        body |= {"company_id": str(company or self.world.company_x), "unit_id": self.units["PCS"]}
        return await self.post("products", **body | values)

    async def pack(
        self, product: str, unit: str, company: UUID | None = None, **values: Any
    ) -> httpx.Response:
        self.made += 1
        body = {"code": f"U{self.made}", "name": unit, "factor": "12", "product_id": product}
        body |= {"company_id": str(company or self.world.company_x), "unit_id": self.units[unit]}
        return await self.post("product-units", **body | values)

    async def change(
        self, kind: str, record_id: str, version: int = 1, **values: Any
    ) -> httpx.Response:
        headers = self.owner | {"If-Match": f'"{version}"'}
        url = f"{API}/{kind}/{record_id}"
        return await self.client.patch(url, headers=headers, json=values)

    async def bin(self, kind: str, record_id: str, version: int = 1) -> None:
        headers = self.owner | {"If-Match": f'"{version}"'}
        r = await self.client.delete(f"{API}/{kind}/{record_id}", headers=headers)
        assert r.status_code == 204, r.text

    async def restore(self, table: str, record_id: str) -> httpx.Response:
        url = f"/api/v1/recycle-bin/{table}/{record_id}/restore"
        return await self.client.post(url, headers=self.owner)


def _made(r: httpx.Response) -> str:
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


@pytest.fixture
async def shop(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None
) -> Shop:
    out = Shop(client, await _owner(app, client, admin_engine, world), world)
    await out.unit("PCS")
    await out.unit("KG")
    await out.unit("LUSIN", "PCS", "12")
    await out.unit("DUS", "PCS", "24")
    await out.unit("KARUNG", "KG", "50")
    return out


async def test_only_units_derived_from_the_stock_unit_are_accepted(shop: Shop) -> None:
    product = _made(await shop.product())
    wrong = _invalid("unit_id", "products.unit_other_kind")
    for unit in ("PCS", "KG", "KARUNG"):  # satuan stok sendiri, dasar lain, turunan dasar lain
        assert _marked(await shop.pack(product, unit)) == wrong
    dozen = _made(await shop.pack(product, "LUSIN"))
    moved = await shop.change("product-units", dozen, unit_id=shop.units["KARUNG"])
    assert _marked(moved) == wrong
    assert _marked(await shop.pack(product, "LUSIN")) == _invalid("unit_id", "record.value_taken")
    for factor in ("0", "-1"):
        r = await shop.pack(product, "DUS", factor=factor)
        assert r.status_code == 422, r.text
        assert r.json()["errors"][0]["loc"][-1] == "factor"
    # Baris di Recycle Bin tidak menghalangi baris baru, tetapi lalu tidak bisa dipulihkan.
    await shop.bin("product-units", dozen)
    _made(await shop.pack(product, "LUSIN"))
    again = await shop.restore("products_product_units", dozen)
    assert _code(again) == (409, "recycle.restore_conflict")


async def test_units_stay_the_same_kind_while_product_units_exist(shop: Shop) -> None:
    product = _made(await shop.product())
    dozen = _made(await shop.pack(product, "LUSIN"))
    stock = _invalid("unit_id", "products.unit_has_product_units")
    used = _invalid("base_unit_id", "products.unit_in_product_unit")
    rebase = {"base_unit_id": shop.units["KG"], "factor": "12"}
    release = {"base_unit_id": None, "factor": None}
    for binned in (False, True):
        if binned:
            await shop.bin("product-units", dozen)
        assert _marked(await shop.change("products", product, unit_id=shop.units["KG"])) == stock
        for change in (rebase, release):
            assert _marked(await shop.change("units", shop.units["LUSIN"], **change)) == used
    # Isi umum satuan tetap boleh diubah; satuan tanpa satuan produk tetap bebas.
    assert (await shop.change("units", shop.units["LUSIN"], factor="13")).status_code == 200
    assert (await shop.change("units", shop.units["DUS"], **rebase)).status_code == 200


async def test_parent_and_unit_are_protected(shop: Shop) -> None:
    product = _made(await shop.product())
    dozen = _made(await shop.pack(product, "LUSIN", barcode="PACK-1"))
    unit = f"{API}/units/{shop.units['LUSIN']}"
    assert _code(await shop.client.delete(unit, headers=shop.owner | FIRST)) == (
        409,
        "record.in_use",
    )
    # Satuan produk ikut terhapus dan pulih bersama produknya; barcodenya bebas selagi terhapus.
    await shop.bin("products", product)
    url = f"{API}/product-units/{dozen}"
    assert (await shop.client.get(url, headers=shop.owner)).status_code == 404
    other = _made(await shop.product(barcode="PACK-1"))
    blocked = await shop.restore("products", product)
    assert _code(blocked) == (409, "recycle.restore_conflict")
    assert (await shop.client.get(url, headers=shop.owner)).status_code == 404
    await shop.bin("products", other)
    assert (await shop.restore("products", product)).status_code == 200
    assert (await shop.client.get(url, headers=shop.owner)).status_code == 200


async def test_a_barcode_points_to_one_product_and_unit(shop: Shop) -> None:
    taken = _invalid("barcode", "record.value_taken")
    first = _made(await shop.product(barcode="A1"))
    second = _made(await shop.product(barcode="B1"))
    # Produk → satuan produk, satuan produk → produk, dan antar satuan produk; juga saat diubah.
    assert _marked(await shop.pack(first, "LUSIN", barcode="B1")) == taken
    assert _marked(await shop.pack(first, "LUSIN", barcode="A1")) == taken
    dozen = _made(await shop.pack(first, "LUSIN", barcode="A12"))
    assert _marked(await shop.pack(second, "DUS", barcode="A12")) == taken
    assert _marked(await shop.product(barcode="A12")) == taken
    assert _marked(await shop.change("products", second, barcode="A12")) == taken
    refused = await shop.change("product-units", dozen, barcode="B1")
    assert _marked(refused) == taken
    assert "B1" not in refused.text
    # Perusahaan lain punya daftar sendiri.
    other = _made(await shop.product(shop.world.company_y, barcode="A12"))
    _made(await shop.pack(other, "LUSIN", shop.world.company_y, barcode="A1"))

    # Pulih dari Recycle Bin, dua arah.
    await shop.bin("product-units", dozen)
    third = _made(await shop.product(barcode="A12"))
    r = await shop.restore("products_product_units", dozen)
    assert _code(r) == (409, "recycle.restore_conflict")
    await shop.bin("products", third)
    assert (await shop.restore("products_product_units", dozen)).status_code == 200
    await shop.bin("products", second)
    _made(await shop.pack(first, "DUS", barcode="B1"))
    assert _code(await shop.restore("products", second)) == (409, "recycle.restore_conflict")


async def test_import_marks_the_barcode_column(shop: Shop, admin_engine: AsyncEngine) -> None:
    _made(await shop.product(barcode="A1"))
    async with admin_engine.connect() as conn:
        sql = text("SELECT code FROM companies WHERE id = :i")
        company = await conn.scalar(sql, {"i": shop.world.company_x})
    rows = f"company_id,code,name,product_id,unit_id,factor,barcode\n{company},X,X,P1,LUSIN,12,A1\n"
    r = await shop.client.post(
        f"{API}/product-units/import", content=rows.encode(), params={"dry_run": "true"},
        headers={"Content-Type": "application/octet-stream"} | shop.owner,
    )  # fmt: skip
    assert r.status_code == 200, r.text
    found = [(i["row"], i["column"], i["code"]) for i in r.json()["issues"]]
    assert found == [(2, "barcode", "record.value_taken")]


async def test_conversion_service(shop: Shop, factory: Factory) -> None:
    product = UUID(_made(await shop.product(barcode="A1")))
    other = UUID(_made(await shop.product()))
    dozen = _made(await shop.pack(str(product), "LUSIN", factor="10", barcode="A10"))
    far = UUID(_made(await shop.product(shop.world.company_y, barcode="A10")))
    units = {code: UUID(value) for code, value in shop.units.items()}
    world = shop.world
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as session:
            convert = UnitConversion(session)
            assert await convert.factor(product, units["PCS"]) == 1
            assert await convert.factor(product, units["LUSIN"]) == 10  # isi produk menang
            assert await convert.factor(other, units["LUSIN"]) == 12  # isi umum
            assert await convert.to_base(product, units["LUSIN"], Decimal("1.5")) == 15
            assert await convert.from_base(product, units["DUS"], Decimal(36)) == Decimal("1.5")
            for unit in (units["KG"], units["KARUNG"]):
                with pytest.raises(RecordFieldInvalid) as caught:
                    await convert.factor(product, unit)
                assert caught.value.reason == "products.unit_other_kind"
            company = world.company_x
            found = await convert.find_by_barcode(company, "A1")
            assert found == BarcodeMatch(product, units["PCS"], Decimal(1))
            found = await convert.find_by_barcode(company, "A10")
            assert found == BarcodeMatch(product, units["LUSIN"], Decimal(10))
            found = await convert.find_by_barcode(world.company_y, "A10")
            assert found == BarcodeMatch(far, units["PCS"], Decimal(1))
            assert await convert.find_by_barcode(company, "nothing") is None
    await shop.bin("product-units", dozen)
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as session:
            convert = UnitConversion(session)
            assert await convert.factor(product, units["LUSIN"]) == 12
            assert await convert.find_by_barcode(world.company_x, "A10") is None


async def _race(factory: Factory, world: World, first: Any, second: Any) -> tuple[str, str]:
    """`first` menulis tanpa commit, `second` harus menunggu lalu ditolak. (field, alasan)."""
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as a, factory() as b:
            await first(a)
            waiting: asyncio.Task[Any] = asyncio.create_task(_run(second(b)))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await a.commit()
            with pytest.raises(RecordFieldInvalid) as caught:
                await waiting
            await b.rollback()
    return caught.value.field, caught.value.reason


async def _run(work: Awaitable[Any]) -> Any:
    return await work


@pytest.mark.parametrize("pack_first", [True, False])
async def test_concurrent_writers_never_share_a_barcode(
    shop: Shop, factory: Factory, pack_first: bool
) -> None:
    product = _made(await shop.product())
    world = shop.world

    async def pack(session: AsyncSession) -> None:
        data = ProductUnitCreate(
            company_id=world.company_x, code="U", name="U", factor="12", barcode="SAME",
            product_id=UUID(product), unit_id=UUID(shop.units["LUSIN"]),
        )  # fmt: skip
        await ProductUnitService(session).create(data)

    async def goods(session: AsyncSession) -> None:
        data = ProductCreate(
            company_id=world.company_x, code="Q", name="Q", kind="stock", barcode="SAME",
            unit_id=UUID(shop.units["PCS"]),
        )  # fmt: skip
        await ProductService(session).create(data)

    pair = (pack, goods) if pack_first else (goods, pack)
    assert await _race(factory, world, *pair) == ("barcode", "record.value_taken")


@pytest.mark.parametrize("target", ["stock unit", "base unit"])
@pytest.mark.parametrize("pack_first", [True, False])
async def test_concurrent_changes_keep_units_the_same_kind(
    shop: Shop, factory: Factory, target: str, pack_first: bool
) -> None:
    product = _made(await shop.product())
    world = shop.world

    async def pack(session: AsyncSession) -> None:
        data = ProductUnitCreate(
            company_id=world.company_x, code="U", name="U", factor="12",
            product_id=UUID(product), unit_id=UUID(shop.units["LUSIN"]),
        )  # fmt: skip
        await ProductUnitService(session).create(data)

    async def change(session: AsyncSession) -> None:
        if target == "stock unit":
            stock = ProductUpdate.model_validate({"unit_id": shop.units["KG"]})
            await ProductService(session).update(UUID(product), stock, expected_version=1)
        else:
            base = UnitUpdate.model_validate({"base_unit_id": shop.units["KG"], "factor": "2"})
            unit = UUID(shop.units["LUSIN"])
            await UnitService(session).update(unit, base, expected_version=1)

    if pack_first:
        reason = (
            ("unit_id", "products.unit_has_product_units")
            if target == "stock unit"
            else ("base_unit_id", "products.unit_in_product_unit")
        )
        assert await _race(factory, world, pack, change) == reason
    else:
        assert await _race(factory, world, change, pack) == (
            "unit_id",
            "products.unit_other_kind",
        )


async def test_migration_down_removes_the_barcode_guard(clean_db: AsyncEngine) -> None:
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    guard = "SELECT count(*) FROM pg_trigger WHERE tgname LIKE '%_barcode_guard'"
    function = "SELECT to_regproc('products_guard_barcode') IS NOT NULL"
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await conn.scalar(text(guard)) == 2
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0038")
        assert await conn.scalar(text(guard)) == 0
        assert not await _exists(conn, function)
        assert not await _exists(
            conn, "SELECT to_regclass('public.products_product_units') IS NOT NULL"
        )
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await conn.scalar(text(guard)) == 2
        await conn.run_sync(run, command.check)
