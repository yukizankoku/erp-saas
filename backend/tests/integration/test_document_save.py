# ruff: noqa: F811
"""Simpan dokumen beserta barisnya lewat `ResourceService` (ADR 0024, #427)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import event, inspect, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.approval import ApprovalSpec
from app.framework.document_lines import out_of_range
from app.framework.documents import check_documents
from app.framework.errors import (
    LineIssue,
    ProblemError,
    RecordApprovalPending,
    RecordInUse,
    RecordLinesInvalid,
    RecordPostedLocked,
    VersionConflict,
    register_record_error_handlers,
)
from app.framework.resource import ResourceRepository, ResourceService, read_records
from app.framework.resource_registry import Resource, ResourceRegistry, resources
from app.framework.resource_schemas import CleanInput, DecimalIn, DecimalStr, PatchInput, RecordRead
from app.framework.ui_meta import (
    Endpoints,
    FieldUI,
    LinesUI,
    ModelUI,
    build_meta,
    i18n_keys,
)
from app.modules.org.schemas import CompanyCreate
from app.modules.org.services import CompanyService
from tests.integration.models import Order, OrderLine, Part
from tests.integration.test_numbering import (  # noqa: F401
    Factory,
    World,
    add_series,
    factory,
    make_world,
    seq_tables,
)


class LineIn(CleanInput):
    id: UUID | None = None
    part_id: UUID
    quantity: DecimalIn
    note: str = Field(default="", max_length=100)


class LineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    position: int
    part_id: UUID
    part_id_label: str | None = None
    quantity: DecimalStr
    note: str
    amount: DecimalStr


class OrderCreate(CleanInput):
    company_id: UUID
    code: str | None = None
    note: str = ""
    lines: list[LineIn] = Field(default_factory=list, max_length=500)


class OrderUpdate(PatchInput):
    note: str | None = None
    lines: list[LineIn] | None = Field(default=None, max_length=500)


class WritableTotal(CleanInput):
    total: DecimalIn


class OrderRead(RecordRead):
    code: str
    note: str
    total: DecimalStr


class OrderDetail(OrderRead):
    lines: list[LineRead] = Field(default_factory=list)


class PartRead(RecordRead):
    code: str


LINES = LinesUI(
    table="rls_test_order_lines",
    input_schema=LineIn,
    read_schema=LineRead,
    fields={"part_id": FieldUI(ref="test.part")},
    min=1,
    computed=("amount",),
)
ORDER_UI = ModelUI(
    key="test.order",
    read_schema=OrderRead,
    create_schema=OrderCreate,
    update_schema=OrderUpdate,
    endpoints=Endpoints("/test/orders"),
    title_field="code",
    lines=LINES,
    computed=("total",),
)
PART_UI = ModelUI(
    key="test.part",
    read_schema=PartRead,
    create_schema=PartRead,
    update_schema=PartRead,
    endpoints=Endpoints("/test/parts"),
    title_field="name",
)


class PartRepository(ResourceRepository[Part]):
    model = Part


class PartService(ResourceService[Part, Any, Any]):
    repository = PartRepository


class OrderRepository(ResourceRepository[Order]):
    model = Order


class OrderService(ResourceService[Order, OrderCreate, OrderUpdate]):
    repository = OrderRepository

    async def prepare_lines(
        self, values: dict[str, Any], lines: list[dict[str, Any]], record: Order | None
    ) -> None:
        issues = [
            ("request.invalid", i, None) for i, row in enumerate(lines) if row["quantity"] <= 0
        ]
        if issues:
            raise RecordLinesInvalid([LineIssue(*issue) for issue in issues])
        for row in lines:
            row["amount"] = row["quantity"] * 100
        values["total"] = sum((row["amount"] for row in lines), Decimal(0))


def _register(monkeypatch: pytest.MonkeyPatch) -> ResourceRegistry:
    monkeypatch.setattr(Part, "__ui__", PART_UI, raising=False)
    monkeypatch.setattr(Order, "__ui__", ORDER_UI, raising=False)
    registry = ResourceRegistry()
    registry.register(Resource("test.part", PartService, {}))
    registry.register(Resource("test.order", OrderService, {}))
    registry.check()
    return registry


class Shop:
    """Satu tenant bernomor otomatis dengan dua barang."""

    def __init__(self, admin: AsyncEngine, factory: Factory) -> None:
        self.admin, self.factory = admin, factory
        self.user = uuid4()

    async def build(self) -> "Shop":
        self.world: World = await make_world(self.admin, self.factory)
        self.company = self.world.company
        await add_series(self.factory, self.world, doc_type="test.order", pattern="SO-{SEQ:3}")
        self.part = await self.add_part("B-1", "Baut")
        self.other_part = await self.add_part("B-2", "Mur")
        return self

    async def add_part(self, code: str, name: str, company: UUID | None = None) -> UUID:
        async with self.act() as s:
            part = await PartRepository(s).create(
                {"code": code, "name": name, "company_id": company or self.company}
            )
            await s.commit()
            return part.id

    @asynccontextmanager
    async def act(self, user: UUID | None = None) -> AsyncIterator[AsyncSession]:
        async with self.factory() as session:
            with tenant_context(
                self.world.tenant, user_id=user or self.user, scope=DataScope(all=True)
            ):
                yield session

    def line(self, quantity: str = "1", **values: Any) -> LineIn:
        return LineIn(**{"part_id": self.part, "quantity": Decimal(quantity)} | values)

    async def create(self, *lines: LineIn) -> Order:
        async with self.act() as s:
            order = await OrderService(s).create(
                OrderCreate(company_id=self.company, lines=list(lines))
            )
            await s.commit()
            return order

    async def patch(
        self, order: Order, version: int | None = None, user: UUID | None = None, **values: Any
    ) -> Order:
        async with self.act(user) as s:
            saved = await OrderService(s).update(
                order.id,
                OrderUpdate(**values),
                expected_version=version if version is not None else await self.version(order),
            )
            await s.commit()
            return saved

    async def detail(self, order: Order) -> OrderDetail:
        async with self.act() as s:
            record = await OrderService(s).get(order.id)
            return (await read_records(OrderDetail, [record], s, None))[0]  # type: ignore[arg-type]

    async def same(self, order: Order) -> list[LineIn]:
        """Kiriman yang tidak mengubah apa pun."""
        return [
            LineIn(id=x.id, part_id=x.part_id, quantity=Decimal(x.quantity), note=x.note)
            for x in (await self.detail(order)).lines
        ]

    async def query(self, sql: str, **params: Any) -> list[Any]:
        async with self.admin.connect() as conn:
            return list(await conn.execute(text(sql), params))

    async def version(self, order: Order) -> int:
        return (await self.query("SELECT version FROM rls_test_orders WHERE id=:i", i=order.id))[
            0
        ].version

    async def snapshot(self) -> list[Any]:
        """Semua yang bisa ditulis satu penyimpanan: dokumen, baris, audit, dan nomor."""
        return [
            await self.query(sql, t=self.world.tenant)
            for sql in (
                "SELECT * FROM rls_test_orders WHERE tenant_id=:t ORDER BY id",
                "SELECT * FROM rls_test_order_lines WHERE tenant_id=:t ORDER BY id",
                "SELECT * FROM audit_log WHERE tenant_id=:t ORDER BY id",
                "SELECT * FROM number_series_counters WHERE tenant_id=:t ORDER BY id",
            )
        ]

    async def set(self, order: Order, **values: Any) -> None:
        table = Order.__table__
        async with self.admin.begin() as conn:
            await conn.execute(update(table).where(table.c.id == order.id).values(**values))


@pytest.fixture
async def shop(
    admin_engine: AsyncEngine, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> Shop:
    registry = _register(monkeypatch)
    monkeypatch.setattr(resources, "_entries", resources._entries | registry._entries)
    return await Shop(admin_engine, factory).build()


def _locs(error: ProblemError) -> list[tuple[str, ...]]:
    return [(*e["loc"][1:], e["code"]) for e in error.errors or ()]


# ------------------------------------------------------------------ simpan & baca


async def test_a_document_is_saved_and_read_with_its_lines(shop: Shop) -> None:
    order = await shop.create(shop.line("2"), shop.line("3", part_id=shop.other_part))
    detail = await shop.detail(order)
    assert (detail.code, detail.version, Decimal(detail.total)) == ("SO-001", 1, Decimal(500))
    assert [(x.position, x.part_id_label, Decimal(x.amount)) for x in detail.lines] == [
        (1, "B-1 — Baut", 200),
        (2, "B-2 — Mur", 300),
    ]
    rows = await shop.query(
        "SELECT company_id, created_by FROM rls_test_order_lines WHERE order_id=:i", i=order.id
    )
    assert {tuple(r) for r in rows} == {(shop.company, shop.user)}


async def test_positions_and_rows_change_only_when_needed(shop: Shop) -> None:
    order = await shop.create(shop.line("1"), shop.line("2"), shop.line("3"))
    first, second, third = await shop.same(order)

    async def stored() -> dict[UUID, Any]:
        rows = await shop.query("SELECT * FROM rls_test_order_lines WHERE order_id=:i", i=order.id)
        return {r.id: r for r in rows}

    before = await stored()
    # Hapus yang tengah, tambah di akhir: baris lain tidak disentuh.
    await shop.patch(order, lines=[first, third, shop.line("4")])
    after = await stored()
    assert after[first.id] == before[first.id] and after[third.id] == before[third.id]
    assert after[second.id].deleted_at is not None and after[second.id].delete_batch_id
    # Sisipkan di depan: yang di bawahnya bergeser, urutan baca mengikuti array.
    sent = [shop.line("5"), *(await shop.same(order))]
    await shop.patch(order, lines=sent)
    lines = (await shop.detail(order)).lines
    assert [Decimal(x.quantity) for x in lines] == [5, 1, 3, 4]
    assert [x.position for x in lines] == sorted({x.position for x in lines})
    # Hanya kepala: kait tetap melihat semua baris, baris tidak berubah.
    unchanged = await stored()
    await shop.patch(order, note="catatan")
    assert await stored() == unchanged
    assert Decimal((await shop.detail(order)).total) == 1300


# ------------------------------------------------------------------ AC1: semua atau tidak


@pytest.mark.parametrize(
    ("bad", "failure"),
    [
        ({"quantity": Decimal(0)}, RecordLinesInvalid),  # aturan modul
        ({"part_id": uuid4()}, RecordLinesInvalid),  # rujukan
        ({"quantity": Decimal(1_000_000)}, IntegrityError),  # database, sesudah nomor diambil
    ],
)
async def test_one_bad_line_saves_nothing(
    shop: Shop, bad: dict[str, Any], failure: type[Exception]
) -> None:
    existing = await shop.create(shop.line("1"))
    lines = [shop.line() for _ in range(149)] + [shop.line(**bad)]
    before = await shop.snapshot()
    with pytest.raises(failure) as refused:
        await shop.create(*lines)
    assert await shop.snapshot() == before
    if isinstance(refused.value, RecordLinesInvalid):
        assert [loc[:2] for loc in _locs(refused.value)] == [("lines", "149")]
    with pytest.raises(failure):
        await shop.patch(existing, note="berubah", lines=lines)
    assert await shop.snapshot() == before
    assert (await shop.create(shop.line())).code == "SO-002"  # tidak ada nomor yang terbuang


# ------------------------------------------------------------------ AC3: status dokumen


async def test_lines_follow_the_document_status(shop: Shop) -> None:
    order = await shop.create(shop.line("1"))
    changed = [*(await shop.same(order)), shop.line("2")]
    for state, error in (
        ({"approval_status": "pending"}, RecordApprovalPending),
        ({"approval_status": "draft", "status": "posted"}, RecordPostedLocked),
    ):
        await shop.set(order, **state)
        before = await shop.snapshot()
        with pytest.raises(error):
            await shop.patch(order, lines=changed)
        assert await shop.snapshot() == before
    assert (RecordApprovalPending.status_code, RecordPostedLocked.status_code) == (409, 422)

    await shop.set(order, status="draft", approval_status="approved", approval_editors=[])
    version = await shop.version(order)
    editor = uuid4()
    saved = await shop.patch(order, user=editor, lines=changed)
    assert (saved.approval_status, saved.version) == ("draft", version + 1)
    row = (await shop.query("SELECT * FROM rls_test_orders WHERE id=:i", i=order.id))[0]
    assert (row.approval_status, row.approval_editors) == ("draft", [editor])


async def test_an_approved_document_stays_approved_when_nothing_changes(shop: Shop) -> None:
    order = await shop.create(shop.line("1"))
    await shop.set(order, approval_status="approved")
    before = await shop.snapshot()
    await shop.patch(order, lines=await shop.same(order))
    assert await shop.snapshot() == before


async def test_submitting_needs_the_minimum_number_of_lines(shop: Shop) -> None:
    order = await shop.create()
    async with shop.act() as s:
        with pytest.raises(RecordLinesInvalid) as refused:
            await OrderService(s).prepare_submit(order.id, expected_version=1)
    assert _locs(refused.value) == [("lines", "record.lines_min")]


# ------------------------------------------------------------------ AC2: satu flush


async def test_saving_costs_the_same_statements_for_20_and_200_lines(
    shop: Shop, app_engine: AsyncEngine
) -> None:
    await shop.create(shop.line())  # pemanasan: baris counter nomor
    statements: list[str] = []

    def note(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    counts = []
    event.listen(app_engine.sync_engine, "before_cursor_execute", note)
    try:
        for size in (20, 200):
            statements.clear()
            order = await shop.create(*(shop.line(str(i + 1)) for i in range(size)))
            counts.append(len(statements))
            assert order.version == 1
    finally:
        event.remove(app_engine.sync_engine, "before_cursor_execute", note)
    assert counts[0] == counts[1], counts


async def test_one_save_raises_the_version_by_exactly_one(shop: Shop) -> None:
    order = await shop.create(*(shop.line("1") for _ in range(20)))
    sent = await shop.same(order)
    for line in sent:
        line.quantity = Decimal(2)
    assert (await shop.patch(order, note="x", lines=sent[1:])).version == 2  # kepala dan baris
    sent = await shop.same(order)
    sent[0].note = "hanya baris"
    assert (await shop.patch(order, lines=sent)).version == 3
    before = await shop.snapshot()
    assert (await shop.patch(order, note="x", lines=await shop.same(order))).version == 3
    assert (await shop.patch(order)).version == 3
    assert await shop.snapshot() == before


async def test_a_stale_version_is_refused(shop: Shop) -> None:
    order = await shop.create(shop.line("1"))
    sent = await shop.same(order)
    await shop.patch(order, lines=[*sent, shop.line("2")])
    before = await shop.snapshot()
    with pytest.raises(VersionConflict):  # bukan galat baris, dan baris baru orang lain selamat
        await shop.patch(order, version=1, lines=sent)
    assert await shop.snapshot() == before


# ------------------------------------------------------------------ id baris & rujukan


async def test_line_ids_must_belong_to_the_document(shop: Shop) -> None:
    order = await shop.create(shop.line("1"), shop.line("2"))
    other = await shop.create(shop.line("3"))
    kept, removed = await shop.same(order)
    await shop.patch(order, lines=[kept])
    before = await shop.snapshot()
    foreign = (await shop.same(other))[0]
    for bad in (foreign, removed, shop.line(id=uuid4())):
        with pytest.raises(RecordLinesInvalid) as refused:
            await shop.patch(order, lines=[kept, bad])
        assert _locs(refused.value) == [("lines", "1", "id", "record.line_unknown")]
    with pytest.raises(RecordLinesInvalid) as refused:
        await shop.patch(order, lines=[kept, kept])
    assert _locs(refused.value) == [("lines", "1", "id", "record.line_duplicate")]
    with pytest.raises(RecordLinesInvalid) as refused:
        await shop.create(foreign)
    assert _locs(refused.value) == [("lines", "0", "id", "record.line_unknown")]
    assert await shop.snapshot() == before


async def test_line_references_never_reveal_what_exists_elsewhere(shop: Shop) -> None:
    async with shop.act() as s:
        company = await CompanyService(s).create(CompanyCreate(code="B", legal_name="PT Lain"))
        await s.commit()
        other_company = company.id
    elsewhere = await shop.add_part("C-1", "Rahasia", other_company)
    stranger = await Shop(shop.admin, shop.factory).build()
    deleted = await shop.add_part("D-1", "Hapus")
    async with shop.act() as s:
        await PartService(s).soft_delete(deleted, expected_version=1)
        await s.commit()
    order = await shop.create(shop.line("1"))
    before = await shop.snapshot()
    seen = set()
    for target in (elsewhere, stranger.part, deleted, uuid4()):
        for save in (
            shop.create(shop.line(part_id=target)),
            shop.patch(order, lines=[shop.line(part_id=target)]),
        ):
            with pytest.raises(RecordLinesInvalid) as refused:
                await save
            seen.add(tuple(_locs(refused.value)))
    assert seen == {(("lines", "0", "part_id", "record.reference_invalid"),)}
    assert await shop.snapshot() == before


async def test_data_used_by_a_line_cannot_be_deleted(shop: Shop) -> None:
    order = await shop.create(shop.line(part_id=shop.other_part), shop.line("1"))

    async def remove() -> None:
        async with shop.act() as s:
            await PartService(s).soft_delete(shop.other_part, expected_version=1)
            await s.commit()

    with pytest.raises(RecordInUse) as refused:
        await remove()
    assert refused.value.errors == ({"loc": ("used_by", "rls_test_orders"), "code": "used"},)
    await shop.patch(order, lines=(await shop.same(order))[1:])
    await remove()  # baris terhapus tidak lagi memakainya


# ------------------------------------------------------------------ kait & pembulatan


async def _thirds(
    self: OrderService, values: dict[str, Any], lines: list[dict[str, Any]], record: Order | None
) -> None:
    for row in lines:
        row["amount"] = row["quantity"] / 3
    values["total"] = sum((row["amount"] for row in lines), Decimal(0))


async def test_computed_values_are_rounded_like_the_column_before_comparing(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(OrderService, "prepare_lines", _thirds)
    order = await shop.create(shop.line("1"), shop.line("0.0000005"))
    detail = await shop.detail(order)
    assert [Decimal(x.quantity) for x in detail.lines] == [1, Decimal("0.000001")]  # setengah naik
    assert Decimal(detail.total) == Decimal("0.3333")
    await shop.set(order, approval_status="approved")
    before = await shop.snapshot()
    sent = await shop.same(order)
    sent[1].quantity = Decimal("0.0000005")
    await shop.patch(order, lines=sent)
    await shop.patch(order)
    assert await shop.snapshot() == before  # versi tetap, persetujuan tidak gugur


def _sort(values: dict[str, Any], lines: list[dict[str, Any]]) -> None:
    lines.sort(key=lambda row: row["quantity"])


def _line_reference(values: dict[str, Any], lines: list[dict[str, Any]]) -> None:
    lines[0]["part_id"] = values["elsewhere"]


@pytest.mark.parametrize("meddle", [_sort, _line_reference])
async def test_a_hook_cannot_reorder_lines_or_change_their_references(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, meddle: Any
) -> None:
    order = await shop.create(shop.line("2"), shop.line("1"))
    elsewhere = uuid4()

    original = OrderService.prepare_lines

    async def hook(
        self: OrderService, values: dict[str, Any], lines: list[dict[str, Any]], record: Any
    ) -> None:
        await original(self, values, lines, record)
        meddle({"elsewhere": elsewhere}, lines)

    monkeypatch.setattr(OrderService, "prepare_lines", hook)
    before = await shop.snapshot()
    for save in (shop.create(shop.line("2"), shop.line("1")), shop.patch(order, note="x")):
        with pytest.raises(ValueError, match="line hooks must not"):
            await save
    assert await shop.snapshot() == before


async def test_a_hook_cannot_change_a_header_reference(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    order = await shop.create(shop.line("1"))
    ui = replace(ORDER_UI, fields={"note": FieldUI(ref="test.part")})
    monkeypatch.setattr(Order, "__ui__", ui)

    async def hook(
        self: OrderService, values: dict[str, Any], lines: list[dict[str, Any]], record: Any
    ) -> None:
        values["note"] = str(uuid4())

    monkeypatch.setattr(OrderService, "prepare_lines", hook)
    before = await shop.snapshot()
    async with shop.act() as s:
        data = OrderCreate.model_construct(company_id=shop.company, code=None, note=None, lines=[])
        with pytest.raises(ValueError, match="reference columns"):
            await OrderService(s).create(data)
    async with shop.act() as s:  # kepala yang tidak dikirim klien pun tidak boleh diganti
        with pytest.raises(ValueError, match="reference columns"):
            await OrderService(s).update(order.id, OrderUpdate(), expected_version=1)
    assert await shop.snapshot() == before


async def _nothing(
    self: OrderService, values: dict[str, Any], lines: list[dict[str, Any]], record: Any
) -> None:
    pass


async def _no_total(
    self: OrderService, values: dict[str, Any], lines: list[dict[str, Any]], record: Any
) -> None:
    for row in lines:
        row["amount"] = Decimal(1)


async def _no_amount(
    self: OrderService, values: dict[str, Any], lines: list[dict[str, Any]], record: Any
) -> None:
    values["total"] = Decimal(1)


@pytest.mark.parametrize(
    ("hook", "column"), [(_nothing, "total"), (_no_total, "total"), (_no_amount, "amount")]
)
async def test_a_hook_that_leaves_a_computed_column_unset_saves_nothing(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, hook: Any, column: str
) -> None:
    order = await shop.create(shop.line("2"))
    before = await shop.snapshot()
    monkeypatch.setattr(OrderService, "prepare_lines", hook)
    # Buat, ubah baris, dan ubah kepala saja: nilai lama tidak pernah dipakai ulang.
    changed = await shop.same(order)
    changed[0].quantity = Decimal(5)
    for save in (
        shop.create(shop.line()),
        shop.patch(order, lines=changed),
        shop.patch(order, note="x"),
    ):
        with pytest.raises(ValueError, match=f"computed columns: .*{column}"):
            await save
    assert await shop.snapshot() == before


async def test_the_hook_gets_computed_columns_empty_and_equal_results_change_nothing(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    order = await shop.create(shop.line("2"), shop.line("1"))
    before = await shop.snapshot()
    original = OrderService.prepare_lines
    seen: list[bool] = []

    async def hook(
        self: OrderService, values: dict[str, Any], lines: list[dict[str, Any]], record: Any
    ) -> None:
        seen.append("total" in values or any("amount" in row for row in lines))
        await original(self, values, lines, record)

    monkeypatch.setattr(OrderService, "prepare_lines", hook)
    await shop.patch(order)
    await shop.patch(order, lines=await shop.same(order))
    assert seen == [False, False]
    assert await shop.snapshot() == before


@pytest.mark.parametrize(
    ("value", "refused"),
    [(10**30, True), (-(10**16), True), (10**16 - 1, False), (0, False)],
)
def test_integer_results_on_decimal_columns_are_range_checked(value: int, refused: bool) -> None:
    assert out_of_range(OrderLine, {"amount": value}) == (["amount"] if refused else [])


def test_float_results_are_a_programming_error() -> None:
    with pytest.raises(ValueError, match="not float"):
        out_of_range(OrderLine, {"amount": 1.5})


def test_computed_columns_need_a_hook_and_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    _register(monkeypatch)

    class Lazy(ResourceService[Order, OrderCreate, OrderUpdate]):
        repository = OrderRepository

    def refused(message: str, service: type[Any] = OrderService, **changes: Any) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(Order, "__ui__", replace(ORDER_UI, **changes))
            with pytest.raises(ValueError, match=message):
                ResourceRegistry().register(Resource("test.order", service, {}))

    refused("override", service=Lazy)
    refused("override", service=Lazy, computed=())  # kolom baris saja
    refused("needs `lines`", lines=None)
    refused("are not columns", computed=("missing",))
    refused("cannot be written", create_schema=WritableTotal)
    refused("cannot be written", lines=replace(LINES, computed=("quantity",)))


# ------------------------------------------------------------------ bentuk galat & deklarasi


async def test_line_errors_have_the_validation_shape_without_values(shop: Shop) -> None:
    app = FastAPI()
    register_record_error_handlers(app)

    @app.post("/orders")
    async def post(data: OrderCreate) -> None:
        async with shop.act() as s:
            await OrderService(s).create(data)

    async def send(lines: list[dict[str, Any]]) -> dict[str, Any]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            body = {"company_id": str(shop.company), "lines": lines}
            response = await client.post("/orders", json=body)
        assert response.status_code == 422
        assert "-7777" not in response.text
        result: dict[str, Any] = response.json()
        return result

    good = {"part_id": str(shop.part), "quantity": "1"}
    bad = await send([good] * 10 + [good | {"quantity": "-7777"}] * 60)
    assert bad["code"] == "record.field_invalid" and len(bad["errors"]) == 50
    assert bad["errors"][0]["loc"] == ["body", "lines", "10"] and bad["errors"][0]["msg"]
    # Galat Pydantic memakai `loc` yang sama, jadi web cukup satu pembaca.
    typed = await send([good, good | {"quantity": -7777.5}])
    assert typed["errors"][0]["loc"] == ["body", "lines", "1", "quantity"]
    with pytest.raises(ValidationError):
        OrderUpdate(lines=None)  # type: ignore[arg-type]
    with pytest.raises(RecordLinesInvalid) as refused:
        async with shop.act() as s:
            data = OrderCreate.model_construct(
                company_id=shop.company, code=None, note="", lines=[shop.line()] * 501
            )
            await OrderService(s).create(data)
    assert _locs(refused.value) == [("lines", "record.lines_max")]


@pytest.mark.parametrize(
    ("amount", "total", "loc"),
    [
        (Decimal("1e16"), Decimal(0), ("body", "lines", "0", "amount")),
        (Decimal("9999999999999999.99999"), Decimal(0), ("body", "lines", "0", "amount")),
        (Decimal("1e200"), Decimal(0), ("body", "lines", "0", "amount")),
        (Decimal(0), Decimal("1e16"), ("body", "total")),
    ],
)
async def test_a_computed_number_that_does_not_fit_is_refused(
    shop: Shop,
    monkeypatch: pytest.MonkeyPatch,
    amount: Decimal,
    total: Decimal,
    loc: tuple[str, ...],
) -> None:
    async def huge(
        self: OrderService, values: dict[str, Any], lines: list[dict[str, Any]], record: object
    ) -> None:
        lines[0]["amount"], values["total"] = amount, total

    monkeypatch.setattr(OrderService, "prepare_lines", huge)
    with pytest.raises(ProblemError) as caught:
        await shop.create(shop.line())
    assert caught.value.status_code == 422
    assert [(tuple(e["loc"]), e["code"]) for e in caught.value.errors] == [
        (loc, "record.number_too_large")
    ]


def test_metadata_describes_the_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    _register(monkeypatch)
    meta = build_meta("test.order", frozenset())
    assert (meta["lines"]["min"], meta["lines"]["max"]) == (1, 500)
    fields = {f["key"]: f for f in meta["lines"]["fields"]}
    assert list(fields) == ["part_id", "quantity", "note", "amount"]
    assert fields["part_id"]["ref"]["model"] == "test.part"
    assert fields["amount"]["readOnly"] and not fields["quantity"]["readOnly"]
    assert "field.test.order.lines.amount" in i18n_keys(ORDER_UI, Order)


def test_unsafe_line_declarations_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _register(monkeypatch)
    check_documents([Order, OrderLine, Part])

    def refused(message: str, **changes: Any) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(Order, "__ui__", replace(ORDER_UI, lines=replace(LINES, **changes)))
            with pytest.raises(ValueError, match=message):
                check_documents([Order])

    refused("__recycle_children__", table="rls_test_parts")
    refused("input schema", input_schema=OrderCreate)
    refused("min <= max", max=501)
    for hidden in (FieldUI(read_perm="test.x.view"), FieldUI(write_perm="test.x.edit")):
        refused("read_perm/write_perm", fields=LINES.fields | {"note": hidden})
    with monkeypatch.context() as patch:
        patch.setattr(inspect(OrderLine), "_sort_key", "a")
        with pytest.raises(ValueError, match="sort after"):
            check_documents([Order])
    with monkeypatch.context() as patch:
        patch.setattr(OrderLine, "__plan_quota__", "max_companies", raising=False)
        with pytest.raises(ValueError, match="quota"):
            check_documents([Order])
    with monkeypatch.context() as patch:
        amount = ApprovalSpec(document_type="test.order", context={"amount": "total"})
        patch.setattr(Order, "__approval__", amount)
        check_documents([Order])  # `total` tidak ada di schema tulis
        with monkeypatch.context() as undeclared:
            undeclared.setattr(Order, "__ui__", replace(ORDER_UI, computed=()))
            with pytest.raises(ValueError, match="approval amount"):
                check_documents([Order])
        for schema in ("create_schema", "update_schema"):
            patch.setattr(Order, "__ui__", replace(ORDER_UI, **{schema: WritableTotal}))
            with pytest.raises(ValueError, match="approval amount"):
                check_documents([Order])
    unchecked = replace(ORDER_UI, lines=replace(LINES, fields={}))
    monkeypatch.setattr(Order, "__ui__", unchecked)
    registry = ResourceRegistry()
    with pytest.raises(ValueError, match="part_id"):
        registry.register(Resource("test.order", OrderService, {}))
