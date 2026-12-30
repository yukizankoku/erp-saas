# ruff: noqa: F811
"""Baris dokumen mengikuti keadaan dokumennya (#341; ADR 0021 §10)."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import delete, insert, null, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.framework.approval import (
    UnguardedDocumentWrite,
    engine_transition,
    keep_approval,
    reopen_on_change,
)
from app.framework.documents import amend_posted, check_documents
from app.framework.errors import (
    ProblemError,
    PurgeBlocked,
    RecordApprovalPending,
    RecordNotFound,
    RecordPostedLocked,
    RecordReferenceInvalid,
    VersionConflict,
)
from app.framework.recycle import RecycleBinService
from app.framework.resource import ResourceService
from app.framework.resource_registry import resources
from app.modules.approval.service import ApprovalService
from tests.integration.models import (
    ApprovalDoc,
    Bill,
    BillLine,
    BillLineRepository,
    BillRepository,
    BillTax,
    Item,
    ItemChild,
)
from tests.integration.test_approval import Setup, act, env, factory, world  # noqa: F401
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

Change = Callable[[AsyncSession, "Books"], Awaitable[Any]]


class Books:
    """Satu dokumen: dua baris aktif, satu baris di Recycle Bin, dan pajak di baris pertama."""

    def __init__(self, env: Setup) -> None:
        self.env = env

    async def build(self) -> "Books":
        async with self.act() as s:
            bill = await BillRepository(s).create({"code": uuid4().hex[:8]})
            first, second, binned = [
                await BillLineRepository(s).create({"bill_id": bill.id, "label": label})
                for label in ("satu", "dua", "tiga")
            ]
            tax = BillTax(line_id=first.id, label="PPN")
            s.add(tax)
            await s.flush()
            await BillLineRepository(s).soft_delete(binned.id, expected_version=1)
            self.bill, self.first, self.second = bill.id, first.id, second.id
            self.binned, self.tax = binned.id, tax.id
            await s.commit()
        return self

    def act(self, user: UUID | None = None) -> Any:
        return act(self.env.factory, self.env.tenant_id, user or self.env.submitter)

    async def set(self, **values: Any) -> None:
        """Keadaan dokumen langsung di database (tanpa penjaga)."""
        table = Bill.__table__
        async with self.env.admin.begin() as conn:
            await conn.execute(update(table).where(table.c.id == self.bill).values(**values))

    async def row(self) -> Any:
        async with self.env.admin.connect() as conn:
            found = await conn.execute(
                text("SELECT * FROM rls_test_bills WHERE id = :i"), {"i": self.bill}
            )
            return found.one()


@pytest.fixture
async def books(env: Setup) -> Books:
    return await Books(env).build()


async def _add(s: AsyncSession, b: Books) -> None:
    await BillLineRepository(s).create({"bill_id": b.bill, "label": "baru"})


async def _edit(s: AsyncSession, b: Books) -> None:
    await BillLineRepository(s).update(b.first, {"label": "ubah"}, expected_version=1)


async def _edit_attribute(s: AsyncSession, b: Books) -> None:
    (await s.get_one(BillLine, b.first)).label = "ubah"
    await s.flush()


async def _delete(s: AsyncSession, b: Books) -> None:
    await BillLineRepository(s).soft_delete(b.first, expected_version=1)


async def _delete_row(s: AsyncSession, b: Books) -> None:
    await s.delete(await s.get_one(BillLine, b.second))
    await s.flush()


async def _restore_attribute(s: AsyncSession, b: Books) -> None:
    (await s.get_one(BillLine, b.binned)).deleted_at = None
    await s.flush()


async def _add_tax(s: AsyncSession, b: Books) -> None:
    s.add(BillTax(line_id=b.second, label="PPh"))
    await s.flush()


async def _edit_tax(s: AsyncSession, b: Books) -> None:
    (await s.get_one(BillTax, b.tax)).label = "ubah"
    await s.flush()


async def _add_line_with_tax(s: AsyncSession, b: Books) -> None:
    line = BillLine(id=uuid4(), bill_id=b.bill, label="baru")
    s.add_all([line, BillTax(line_id=line.id, label="PPN")])
    await s.flush()


CHANGES: list[Change] = [
    *(_add, _edit, _edit_attribute, _delete, _delete_row, _restore_attribute),
    *(_add_tax, _edit_tax, _add_line_with_tax),
]


@pytest.mark.parametrize("change", CHANGES)
async def test_lines_follow_their_document(books: Books, change: Change) -> None:
    async def attempt(context: Any = None) -> None:
        async with books.act() as s:
            with context or nullcontext():
                await change(s, books)
            await s.commit()

    before = await books.row()
    for state, error in (
        ({"status": "posted"}, RecordPostedLocked),
        ({"status": "draft", "approval_status": "pending"}, RecordApprovalPending),
        ({"approval_status": "approved"}, UnguardedDocumentWrite),
    ):
        await books.set(**state)
        with pytest.raises(error):
            await attempt()
    for state, error in (
        ({"status": "posted"}, RecordPostedLocked),
        ({"status": "draft", "approval_status": "pending"}, RecordApprovalPending),
    ):
        await books.set(**state)
        with pytest.raises(error):  # pilihan untuk `approved` tidak membuka yang lain
            await attempt(reopen_on_change())
    assert (await books.row()).version == before.version

    await books.set(approval_status="approved", approval_editors=[])
    await attempt(reopen_on_change())
    after = await books.row()
    assert (after.approval_status, after.version) == ("draft", before.version + 1)
    assert after.approval_editors == [books.env.submitter]


async def test_a_draft_document_records_who_changed_its_lines(books: Books) -> None:
    before = await books.row()
    async with books.act(books.env.mgr1) as s:
        bill = await s.get_one(Bill, books.bill)
        await _add(s, books)
        await _edit(s, books)
        assert bill.version == before.version + 2  # objek di sesi ikut segar
        await s.commit()
    after = await books.row()
    assert set(after.approval_editors) == {books.env.submitter, books.env.mgr1}
    assert (after.updated_by, after.version) == (books.env.mgr1, before.version + 2)
    async with books.act() as s:  # yang memposting dengan versi lama ditolak
        with pytest.raises(VersionConflict):
            await BillRepository(s).update(
                books.bill, {"status": "posted"}, expected_version=before.version
            )


async def test_whoever_changed_a_line_cannot_approve(books: Books) -> None:
    env = books.env
    async with act(env.factory, env.tenant_id, env.submitter) as s:
        svc = ApprovalService(s)
        flow = await svc.create_flow("test.bill", "Tagihan")
        version = await svc.create_draft_version(flow.id)
        route = await svc.add_route(version.id, name="Default", priority=99)
        await env._levels(svc, route.id, ["role"])
        await svc.publish(version.id)
        await s.commit()
    async with books.act(env.mgr1) as s:
        await _add(s, books)
        await s.commit()
    async with books.act() as s:
        sent = await ApprovalService(s).submit("test.bill", books.bill)
        await s.commit()
    assert sent.request is not None
    with pytest.raises(ProblemError) as refused:
        await env.decide(env.mgr1, sent.request.id)
    assert refused.value.code == "approval.self_approval"
    assert (await env.decide(env.mgr2, sent.request.id)).document_status == "approved"


async def test_deleting_and_restoring_a_document_moves_its_lines(books: Books) -> None:
    await books.set(approval_status="approved")
    async with books.act() as s:
        repo = BillRepository(s)
        await repo.soft_delete(books.bill, expected_version=(await books.row()).version)
        await s.commit()
        restored = await RecycleBinService.system(s).restore("rls_test_bills", books.bill)
        await s.commit()
    assert len(restored.restored) == 4  # dokumen, dua baris, satu pajak
    assert (await books.row()).approval_status == "approved"  # isinya tetap yang disetujui


async def test_restoring_one_line_reopens_the_document(books: Books) -> None:
    await books.set(approval_status="approved")
    async with books.act() as s:
        await RecycleBinService.system(s).restore("rls_test_bill_lines", books.binned)
        await s.commit()
    assert (await books.row()).approval_status == "draft"


async def test_a_line_deleted_before_posting_can_still_be_purged(books: Books) -> None:
    await books.set(status="posted")
    async with books.act() as s:
        bin_ = RecycleBinService.system(s)
        with pytest.raises(RecordPostedLocked):
            await bin_.restore("rls_test_bill_lines", books.binned)
        assert (await bin_.purge("rls_test_bill_lines", books.binned)).purged == 1


async def test_posted_documents_change_only_named_columns(books: Books) -> None:
    other = uuid4()
    await books.set(status="posted", approval_status="approved")

    async def write(**values: Any) -> None:
        bill = await s.get_one(Bill, books.bill)
        for name, value in values.items():
            setattr(bill, name, value)
        await s.flush()

    async with books.act() as s:
        for values in ({"code": "x"}, {"status": "draft"}, {"reversed_by_id": other}):
            with pytest.raises((RecordPostedLocked, UnguardedDocumentWrite)):
                await write(**values)
            await s.rollback()
        with pytest.raises(RecordPostedLocked):
            await s.delete(await s.get_one(Bill, books.bill))
            await s.flush()
        await s.rollback()

        bill = await s.get_one(Bill, books.bill)
        with amend_posted(bill, "reversed_by_id", "status"):
            for values in (
                {"code": "x"},
                {"reversed_by_id": other, "code": "x"},
                {"status": "draft"},  # tidak pernah kembali bisa diedit
            ):
                with pytest.raises(RecordPostedLocked):
                    await write(**values)
                await s.rollback()
            with pytest.raises(RecordPostedLocked):
                await _add(s, books)  # barisnya tetap terkunci
            await s.rollback()
            bill = await s.get_one(Bill, books.bill)
        with amend_posted(bill, "reversed_by_id", "status"):
            await BillRepository(s).update(
                bill.id,
                {"reversed_by_id": other, "status": "reversed"},
                expected_version=bill.version,
            )
        await s.commit()
    row = await books.row()
    assert (row.reversed_by_id, row.status, row.approval_status) == (other, "reversed", "approved")


async def test_amending_needs_a_posted_document_and_business_columns(books: Books) -> None:
    async with books.act() as s:
        bill = await s.get_one(Bill, books.bill)
        with pytest.raises(UnguardedDocumentWrite), amend_posted(bill, "reversed_by_id"):
            pass
        for columns in ((), ("deleted_at",), ("karangan",), ("id",)):
            with pytest.raises(ValueError), amend_posted(bill, *columns):
                pass


async def test_a_new_document_is_saved_posted_with_its_lines(books: Books) -> None:
    """Jurnal balik: dokumen dan barisnya dibuat sekaligus dalam keadaan terposting."""
    async with books.act() as s:
        bill = Bill(id=uuid4(), code="balik", status="posted")
        s.add_all([bill, BillLine(bill_id=bill.id, label="satu")])
        await s.flush()
        s.add(BillLine(bill_id=bill.id, label="susulan"))
        with pytest.raises(RecordPostedLocked):
            await s.flush()


async def test_module_code_keeps_the_approval_while_it_changes_lines(books: Books) -> None:
    await books.set(approval_status="approved")
    async with books.act() as s:
        bill = await s.get_one(Bill, books.bill)
        line = await s.get_one(BillLine, books.first)
        line.label = "isian pengguna"
        with pytest.raises(UnguardedDocumentWrite), keep_approval(bill):
            pass  # baris yang belum tersimpan akan ikut lolos
        await s.rollback()
        bill = await s.get_one(Bill, books.bill)
        with keep_approval(bill):
            await _edit(s, books)
            bill.status = "posted"
            await s.flush()
            with pytest.raises(RecordPostedLocked):
                await _add(s, books)


async def test_the_engine_never_decides_with_unsaved_lines(books: Books) -> None:
    async with books.act() as s:
        bill = await s.get_one(Bill, books.bill)
        s.add(BillLine(bill_id=books.bill, label="susulan"))
        with engine_transition(), pytest.raises(UnguardedDocumentWrite):
            bill.approval_status = "approved"
            await s.flush()


async def test_a_document_and_its_lines_change_in_one_flush(books: Books) -> None:
    await books.set(approval_status="approved", approval_editors=[])
    async with books.act() as s:
        with reopen_on_change():
            (await s.get_one(Bill, books.bill)).code = "baru"
            (await s.get_one(BillLine, books.first)).label = "ubah"
            (await s.get_one(BillTax, books.tax)).label = "ubah"
            await s.flush()
        await s.commit()
    row = await books.row()
    assert (row.code, row.approval_status) == ("baru", "draft")
    assert row.approval_editors == [books.env.submitter]


async def test_lines_stay_with_their_document(books: Books) -> None:
    other = await Books(books.env).build()
    async with books.act() as s:
        with pytest.raises(UnguardedDocumentWrite, match="cannot move"):
            await BillLineRepository(s).update(
                books.first, {"bill_id": other.bill}, expected_version=1
            )
        await s.rollback()
        with pytest.raises(RecordReferenceInvalid):
            await BillLineRepository(s).create({"bill_id": uuid4(), "label": "x"})
        await s.rollback()
        with pytest.raises(UnguardedDocumentWrite, match="must be set"):
            s.add(BillLine(label="x"))
            await s.flush()


@pytest.mark.parametrize(
    "statement",
    [
        update(BillLine).values(label="x"),
        delete(BillTax),
        insert(BillLine).values(label="x"),
    ],
)
async def test_bulk_writes_to_lines_are_refused(books: Books, statement: Any) -> None:
    async with books.act() as s:
        with pytest.raises(UnguardedDocumentWrite):
            await s.execute(statement)


async def _bin_document(s: AsyncSession, b: Books) -> None:
    await BillRepository(s).soft_delete(b.bill, expected_version=(await b.row()).version)
    await s.commit()


async def test_a_deleted_document_comes_back_with_all_its_lines(books: Books) -> None:
    """Satu baris tidak bisa hilang permanen atau berubah selagi dokumennya di Recycle Bin."""
    await books.set(approval_status="approved", approval_editors=[])
    async with books.act() as s:
        bin_ = RecycleBinService.system(s)
        await _bin_document(s, books)
        for table, record in (("lines", books.second), ("taxes", books.tax)):
            with pytest.raises(PurgeBlocked):
                await bin_.purge(f"rls_test_bill_{table}", record)
        assert (await bin_.purge("rls_test_bill_lines", books.binned)).purged == 1  # bukan isinya
        await s.commit()
        for change in (_edit_binned, _rebatch, _delete_binned):
            with pytest.raises(UnguardedDocumentWrite):
                await change(s, books)
            await s.rollback()
        await bin_.restore("rls_test_bills", books.bill)
        await s.commit()
    row = await books.row()
    assert (row.approval_status, row.approval_editors) == ("approved", [])

    async with books.act() as s:
        await _bin_document(s, books)
        summary = await RecycleBinService.system(s).purge("rls_test_bills", books.bill)
        assert summary.purged == 4  # dokumen, dua baris, satu pajak


async def _edit_binned(s: AsyncSession, b: Books) -> None:
    (await s.get_one(BillLine, b.second)).label = "diubah di bin"
    await s.flush()


async def _delete_binned(s: AsyncSession, b: Books) -> None:
    await s.delete(await s.get_one(BillTax, b.tax))
    await s.flush()


async def _rebatch(s: AsyncSession, b: Books) -> None:
    (await s.get_one(BillLine, b.second)).delete_batch_id = uuid4()
    await s.flush()


async def test_the_module_never_posts_content_it_has_not_seen(books: Books) -> None:
    """Kode modul memegang salinan lama; `keep_approval` tidak boleh mengesahkan isi yang baru."""
    await books.set(approval_status="approved")
    async with books.act() as s:
        bill = await s.get_one(Bill, books.bill)
        async with books.act(books.env.mgr1) as other:
            with reopen_on_change():
                await _add(other, books)
            await other.commit()
        with pytest.raises(VersionConflict), keep_approval(bill):
            await _add(s, books)
    row = await books.row()
    assert (row.status, row.approval_status) == ("draft", "draft")


async def test_the_guard_reads_the_database_not_the_objects(books: Books) -> None:
    other = await Books(books.env).build()
    await books.set(status="posted")

    async def mark_then_delete(s: AsyncSession) -> None:
        line = await s.get_one(BillLine, books.first)
        line.deleted_at = datetime.now(UTC)
        await s.delete(line)

    async def move_then_delete(s: AsyncSession) -> None:
        line = await s.get_one(BillLine, books.second)
        line.bill_id = other.bill
        await s.delete(line)

    async def new_line_as_deleted(s: AsyncSession) -> None:
        s.add(BillLine(bill_id=books.bill, label="x", deleted_at=null()))

    async def change_id(s: AsyncSession) -> None:
        bill = await s.get_one(Bill, books.bill)
        bill.id, bill.code = uuid4(), "x"

    async def change_id_then_delete(s: AsyncSession) -> None:
        bill = await s.get_one(Bill, books.bill)
        bill.id = uuid4()
        await s.delete(bill)

    async def change_author(s: AsyncSession) -> None:
        (await s.get_one(Bill, books.bill)).created_by = uuid4()

    async def change_line_author(s: AsyncSession) -> None:
        (await s.get_one(BillLine, books.first)).created_by = uuid4()

    before = await books.row()
    for trick in (
        *(mark_then_delete, move_then_delete, new_line_as_deleted),
        *(change_id, change_id_then_delete, change_author, change_line_author),
    ):
        async with books.act() as s:
            await trick(s)
            with pytest.raises((RecordPostedLocked, UnguardedDocumentWrite)):
                await s.flush()
    assert await books.row() == before


# ------------------------------------------------------------------ service bersama & kunci


class LineIn(BaseModel):
    bill_id: UUID | None = None
    label: str = ""


class BillLineService(ResourceService[BillLine, LineIn, LineIn]):
    repository = BillLineRepository


@pytest.fixture
def lines(monkeypatch: pytest.MonkeyPatch) -> type[BillLineService]:
    monkeypatch.setattr(BillLine, "__ui__", SimpleNamespace(fields={}), raising=False)
    entry = SimpleNamespace(model=BillLine)
    monkeypatch.setattr(resources, "_entries", resources._entries | {"test.bill_line": entry})
    return BillLineService


async def test_user_changes_through_the_service_reopen_the_document(
    books: Books, lines: type[BillLineService]
) -> None:
    async def create(svc: BillLineService) -> Any:
        return await svc.create(LineIn(bill_id=books.bill, label="baru"))

    async def edit(svc: BillLineService) -> Any:
        return await svc.update(books.first, LineIn(label="ubah"), expected_version=1)

    async def remove(svc: BillLineService) -> Any:
        return await svc.soft_delete(books.second, expected_version=1)

    for change in (create, edit, remove):
        await books.set(approval_status="approved")
        async with books.act() as s:
            await change(lines(s))
            await s.commit()
        assert (await books.row()).approval_status == "draft", change.__name__


async def _in_order(books: Books, *calls: Awaitable[Any]) -> list[Any]:
    """Jalankan bersamaan; semuanya mengantre di baris dokumen itu, sesuai urutannya."""
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    tasks: list[asyncio.Future[Any]] = []
    admin: AsyncEngine = books.env.admin
    async with admin.connect() as holder, admin.connect() as watch:
        await holder.execute(
            text("SELECT 1 FROM rls_test_bills WHERE id = :i FOR UPDATE"), {"i": books.bill}
        )
        for number, call in enumerate(calls, start=1):
            tasks.append(asyncio.ensure_future(call))
            async with asyncio.timeout(2):
                while await watch.scalar(waiting) != number:
                    await watch.rollback()
                    await asyncio.sleep(0.02)
        await holder.rollback()
    return await asyncio.gather(*tasks, return_exceptions=True)


async def test_lines_and_posting_wait_for_each_other(
    books: Books, lines: type[BillLineService]
) -> None:
    version = (await books.row()).version

    async def post() -> str:
        async with books.act() as s:
            await BillRepository(s).update(
                books.bill, {"status": "posted"}, expected_version=version
            )
            await s.commit()
            return "posted"

    async def add() -> str:
        async with books.act() as s:
            await _add(s, books)
            await s.commit()
            return "added"

    async def remove() -> str:
        async with books.act() as s:
            await lines(s).soft_delete(books.first, expected_version=1)
            await s.commit()
            return "removed"

    # Baris lebih dulu: yang memposting belum melihatnya, jadi ditolak.
    added, posted = await _in_order(books, add(), post())
    assert added == "added" and isinstance(posted, VersionConflict)
    version = (await books.row()).version
    # Posting lebih dulu: baris yang menunggu membaca keadaan terbaru.
    posted, added, removed = await _in_order(books, post(), add(), remove())
    assert posted == "posted"
    assert isinstance(added, RecordPostedLocked) and isinstance(removed, RecordPostedLocked)


async def test_deleting_a_document_and_its_line_never_deadlocks(
    books: Books, lines: type[BillLineService]
) -> None:
    version = (await books.row()).version

    async def remove_document() -> str:
        async with books.act() as s:
            await BillRepository(s).soft_delete(books.bill, expected_version=version)
            await s.commit()
            return "removed"

    async def remove_line() -> None:
        async with books.act() as s:
            await lines(s).soft_delete(books.first, expected_version=1)
            await s.commit()

    document, line = await _in_order(books, remove_document(), remove_line())
    assert document == "removed"
    assert isinstance(line, RecordNotFound)  # sudah ikut terhapus bersama dokumennya


async def test_two_people_can_add_lines_at_the_same_time(books: Books) -> None:
    async def add(user: UUID, *, seen: bool = False) -> str:
        async with books.act(user) as s:
            held = await s.get_one(Bill, books.bill) if seen else None  # basi selagi menunggu
            await _add(s, books)
            await s.commit()
            return "added" if held is None else "added to a stale document"

    before = (await books.row()).version
    first, second, stale = await _in_order(
        books, add(books.env.mgr1), add(books.env.mgr2), add(books.env.director, seen=True)
    )
    assert (first, second) == ("added", "added")
    assert isinstance(stale, VersionConflict)
    assert (await books.row()).version == before + 2


# ------------------------------------------------------------------ pemeriksaan startup


def test_startup_rejects_models_that_blind_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    models = [Bill, BillLine, BillTax, ApprovalDoc, Item, ItemChild]
    check_documents(models)
    check_documents()  # model aplikasi

    with monkeypatch.context() as m:
        m.setattr(BillLine, "__attachment_parent__", "test.bill_line", raising=False)
        with pytest.raises(ValueError, match="attach files to the document"):
            check_documents(models)
    with monkeypatch.context() as m:
        ui = SimpleNamespace(fields={}, update_schema=LineIn)
        m.setattr(BillLine, "__ui__", ui, raising=False)
        with pytest.raises(ValueError, match="cannot move"):
            check_documents(models)
    with monkeypatch.context() as m:
        m.setattr(Bill, "__recycle_children__", ())
        with pytest.raises(ValueError, match=r"BillLine\.bill_id: add BillLine to Bill"):
            check_documents(models)
        m.setattr(BillLine, "__document_links__", ("bill_id",), raising=False)
        check_documents(models)
    with monkeypatch.context() as m:
        m.setattr(Item, "__recycle_children__", ("rls_test_item_children",), raising=False)
        m.setattr(Item, "__posted_statuses__", {"posted"}, raising=False)
        with pytest.raises(ValueError, match="needs a set and a column 'status'"):
            check_documents(models)
        m.setattr(Item, "__posted_column__", "name", raising=False)
        with pytest.raises(ValueError, match="no relationship"):
            check_documents(models)


def test_startup_rejects_a_posted_state_the_guard_cannot_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for value in (True, property(lambda self: True)):
        with monkeypatch.context() as m:
            m.setattr(BillTax, "is_posted", value, raising=False)
            with pytest.raises(ValueError, match="must be a method"):
                check_documents([BillTax])
    with monkeypatch.context() as m:
        m.setattr(Item, "is_posted", lambda self: False, raising=False)
        with pytest.raises(ValueError, match="sees columns only"):
            check_documents([Item])
    with monkeypatch.context() as m:
        m.setattr(Bill, "__posted_statuses__", "posted")
        with pytest.raises(ValueError, match="needs a set"):
            check_documents([Bill])


def test_a_required_link_to_a_postable_document_must_be_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lupa `__recycle_children__` pada baris faktur tidak boleh lolos hanya karena FK-nya `ref`."""
    ui = SimpleNamespace(fields={"bill_id": SimpleNamespace(ref="test.bill")}, update_schema=None)
    monkeypatch.setattr(BillLine, "__ui__", ui, raising=False)
    monkeypatch.setattr(Bill, "__recycle_children__", ())
    with pytest.raises(ValueError, match="add BillLine to Bill"):
        check_documents([BillLine])
    with monkeypatch.context() as m:
        m.setattr(BillLine.__table__.c.bill_id, "nullable", True)
        check_documents([BillLine])  # rujukan opsional, mis. faktur asal
    monkeypatch.setattr(BillLine, "__document_links__", ("bill_id",), raising=False)
    check_documents([BillLine])
