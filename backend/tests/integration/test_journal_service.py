# ruff: noqa: F811
"""Service posting jurnal, jurnal balik, peran akun, dan penjaga akun (#425, ACC-02/ACC-03)."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.tenancy.context import DataScope, tenant_context
from app.framework.errors import (
    AccountRoleUnmapped,
    JournalAlreadyReversed,
    JournalSourcePosted,
    PeriodLocked,
    RecordFieldInvalid,
    RecordInUse,
    RecordNotFound,
    RecordReferenceInvalid,
    ScopeDenied,
)
from app.modules.accounting.account_roles import ROLE_TYPES, AccountRoleService
from app.modules.accounting.account_service import AccountService
from app.modules.accounting.generated.schemas import AccountUpdate
from app.modules.accounting.journal_service import DOC_TYPE, Entry, JournalService, Source
from app.modules.accounting.models import Journal
from app.modules.accounting.period_service import PeriodService
from app.modules.numbering.errors import SeriesUnavailable
from app.modules.numbering.schemas import SeriesCreate
from app.modules.numbering.service import NumberingService
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import factory  # noqa: F401
from tests.isolation.generated import enable_generated_modules

DAY = date(2026, 12, 15)
ALL = DataScope(all=True)


def money(value: str) -> Decimal:
    return Decimal(value)


class Books:
    """Satu perusahaan berbagan akun template, berseri nomor jurnal."""

    def __init__(self, factory: Factory, world: World, admin: AsyncEngine) -> None:
        self.factory, self.world, self.admin = factory, world, admin
        self.company = world.company_x
        self.accounts: dict[str, UUID] = {}
        self.by_type: dict[str, UUID] = {}

    @asynccontextmanager
    async def tx(
        self, *, scope: DataScope = ALL, tenant: UUID | None = None, **context: Any
    ) -> AsyncIterator[AsyncSession]:
        """Satu transaksi role aplikasi; commit bila blok selesai tanpa galat."""
        async with self.factory() as session:
            with tenant_context(tenant or self.world.tenant_id, scope=scope, **context):
                yield session
                await session.commit()

    async def setup(self, company: UUID) -> dict[str, UUID]:
        async with self.tx() as s:
            await AccountService(s).install_template(company, "trade", "id")
            series = SeriesCreate(
                company_id=company,
                doc_type=DOC_TYPE,
                pattern="JU/{YYYY}/{MM}/{SEQ:4}",
                reset_period="monthly",
            )
            await NumberingService(s).create_series(series)
        rows = await self.sql(
            "SELECT code, id, account_type, is_group FROM accounting_accounts "
            "WHERE company_id = :c ORDER BY code",
            c=company,
        )
        for row in rows:
            if not row.is_group:
                self.by_type.setdefault(row.account_type, row.id)
        return {row.code: row.id for row in rows}

    async def sql(self, query: str, **values: Any) -> list[Any]:
        async with self.admin.connect() as conn:
            return list((await conn.execute(text(query), values)).all())

    async def count(self, table: str = "accounting_journals") -> int:
        query = f"SELECT count(*) AS n FROM {table} WHERE tenant_id = :t"  # noqa: S608
        return int((await self.sql(query, t=self.world.tenant_id))[0].n)

    def sale(self, amount: str = "100") -> list[Entry]:
        return [
            Entry(self.accounts["1110"], debit=money(amount)),
            Entry(self.accounts["4100"], credit=money(amount)),
        ]

    async def post(
        self, entries: list[Entry] | None = None, day: date = DAY, **values: Any
    ) -> Journal:
        async with self.tx() as s:
            return await JournalService(s).post(self.company, day, entries or self.sale(), **values)

    async def activate_series(self, *, active: bool) -> None:
        async with self.admin.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE number_series SET active = :a WHERE company_id = :c AND doc_type = :d"
                ),
                {"a": active, "c": self.company, "d": DOC_TYPE},
            )

    async def reverse(self, journal_id: UUID, on: date = DAY) -> Journal:
        async with self.tx() as s:
            return await JournalService(s).reverse(journal_id, on)

    async def lines(self, journal_id: UUID) -> list[tuple[UUID, Decimal, Decimal]]:
        rows = await self.sql(
            "SELECT account_id, debit, credit FROM accounting_journal_lines "
            "WHERE journal_id = :j ORDER BY position",
            j=journal_id,
        )
        return [(r.account_id, r.debit, r.credit) for r in rows]

    async def role(self, role: str, account: UUID) -> None:
        async with self.tx() as s:
            await AccountRoleService(s).set_role(self.company, role, account)

    async def edit(self, account: UUID, **values: Any) -> None:
        async with self.tx() as s:
            service = AccountService(s)
            record = await service.get(account)
            data = AccountUpdate.model_validate(values)
            await service.update(account, data, expected_version=record.version)

    async def delete(self, account: UUID, s: AsyncSession) -> None:
        service = AccountService(s)
        record = await service.get(account)
        await service.soft_delete(account, expected_version=record.version)


@pytest.fixture
async def books(
    admin_engine: AsyncEngine, app: Any, world: World, factory: Factory, att_tables: None
) -> Books:
    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)
    found = Books(factory, world, admin_engine)
    found.accounts = await found.setup(world.company_x)
    return found


async def _refused(action: Awaitable[Any], reason: str) -> None:
    with pytest.raises(RecordFieldInvalid) as caught:
        await action
    assert caught.value.reason == reason


async def _blocked(admin: AsyncEngine, task: asyncio.Task[Any]) -> None:
    """Sampai `task` benar-benar menunggu kunci transaksi lain."""
    sql = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    for _ in range(100):
        async with admin.connect() as conn:
            if await conn.scalar(sql):
                return
        assert not task.done(), "tidak menunggu kunci"
        await asyncio.sleep(0.02)
    pytest.fail("tidak menunggu kunci")


Step = Callable[[AsyncSession], Awaitable[Any]]


async def _race(books: Books, first: Step, second: Step) -> BaseException | None:
    """`first` berjalan tanpa commit, `second` menyusul dan harus menunggu; kembalikan galatnya."""

    async def follow() -> None:
        async with books.tx() as s:
            await second(s)

    async with books.tx() as s:
        await first(s)
        task = asyncio.create_task(follow())
        await _blocked(books.admin, task)
    [result] = await asyncio.gather(task, return_exceptions=True)
    return result


async def test_a_posted_journal_gets_the_number_of_its_own_month(books: Books) -> None:
    source = Source("sales.invoice", uuid4(), "posted")
    journal = await books.post(source=source, memo="Faktur")
    assert (journal.status, journal.number) == ("posted", "JU/2026/12/0001")
    assert journal.posted_at is not None
    assert (journal.source_type, journal.source_id, journal.source_event) == (
        source.type,
        source.id,
        source.event,
    )
    cash, sales = books.accounts["1110"], books.accounts["4100"]
    assert await books.lines(journal.id) == [(cash, 100, 0), (sales, 0, 100)]
    january = await books.post(day=date(2027, 1, 2))
    # Jurnal Desember yang diposting belakangan tetap memakai seri Desember.
    late = await books.post(day=date(2026, 12, 31))
    assert (january.number, late.number) == ("JU/2027/01/0001", "JU/2026/12/0002")


AMOUNTS = st.decimals(min_value="0.0001", max_value="999999999999.9999", places=4)
PICK = st.integers(min_value=0, max_value=3)


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(pairs=st.lists(st.tuples(AMOUNTS, PICK, PICK), min_size=1, max_size=5))
async def test_journals_balance_and_reversals_cancel_them(
    books: Books, pairs: list[tuple[Decimal, int, int]]
) -> None:
    pool = [books.accounts[code] for code in ("1110", "1120", "1130", "4100")]
    entries = [Entry(pool[debit], debit=amount) for amount, debit, _ in pairs]
    entries += [Entry(pool[credit], credit=amount) for amount, _, credit in pairs]
    journal = await books.post(entries)
    reversal = await books.reverse(journal.id)
    original, reversed_ = await books.lines(journal.id), await books.lines(reversal.id)
    assert original == [(e.account, e.debit, e.credit) for e in entries]
    assert reversed_ == [(account, credit, debit) for account, debit, credit in original]
    unbalanced = await books.sql(
        "SELECT journal_id FROM accounting_journal_lines WHERE tenant_id = :t "
        "GROUP BY journal_id HAVING sum(debit) <> sum(credit)",
        t=books.world.tenant_id,
    )
    balances = await books.sql(
        "SELECT account_id, sum(debit - credit) AS balance FROM accounting_journal_lines "
        "WHERE journal_id IN (:a, :b) GROUP BY account_id",
        a=journal.id,
        b=reversal.id,
    )
    assert not unbalanced
    assert all(row.balance == 0 for row in balances)


async def test_bad_journals_are_refused_and_leave_nothing(books: Books) -> None:
    cash, sales = books.accounts["1110"], books.accounts["4100"]

    def two(debit: Any, credit: Any = None, **other: Any) -> list[Entry]:
        return [
            Entry(cash, debit=debit, **other),
            Entry(sales, credit=debit if credit is None else credit),
        ]

    for entries, reason in (
        ([], "entries_too_few"),
        ([Entry(cash, debit=money("1"))], "entries_too_few"),
        (two(money("100"), money("99.9999")), "unbalanced"),
        (two(money("-1")), "amount_invalid"),
        (two(money("0")), "amount_invalid"),
        ([*two(money("1")), Entry(cash)], "amount_invalid"),
        (
            [Entry(cash, money("2"), money("1")), Entry(sales, credit=money("1"))],
            "amount_invalid",
        ),
        (two(1.5), "amount_invalid"),
        (two(money("NaN")), "amount_invalid"),
        (two(money("Infinity")), "amount_invalid"),
        (two(money("1.00001")), "amount_precision"),
        (two(money("1.0000000000000000000000000000001")), "amount_precision"),
        (two(money("10000000000000000")), "amount_range"),
        (two(money("1E+40")), "amount_range"),
    ):
        await _refused(books.post(entries or [Entry(cash)]), f"accounting.{reason}")
    await _refused(books.post(source=Source("", uuid4(), "posted")), "accounting.source_invalid")
    assert await books.count() == 0
    # Batas atas dan nol di ekor diterima; nomor pertama belum terpakai oleh yang gagal.
    top = await books.post(two(money("9999999999999999.9999")))
    assert top.number == "JU/2026/12/0001"
    await books.post(two(money("1.500000")))


async def test_accounts_must_be_usable_and_ours(books: Books) -> None:
    cash, sales = books.accounts["1110"], books.accounts["4100"]
    elsewhere = await books.setup(books.world.company_y)

    def with_account(account: UUID | str) -> list[Entry]:
        return [Entry(account, debit=money("1")), Entry(sales, credit=money("1"))]

    await _refused(books.post(with_account(books.accounts["1100"])), "accounting.account_group")
    await books.edit(cash, is_inactive=True)
    await _refused(books.post(with_account(cash)), "accounting.account_inactive")
    gone = books.accounts["1120"]
    async with books.tx() as s:
        await books.delete(gone, s)
    for account in (gone, elsewhere["1110"], uuid4()):
        with pytest.raises(RecordReferenceInvalid):
            await books.post(with_account(account))
    await _refused(books.post(with_account("nonsense")), "accounting.role_unknown")
    with pytest.raises(AccountRoleUnmapped) as unmapped:
        await books.post(with_account("receivable"))
    assert unmapped.value.details == {"role": "receivable"}
    assert await books.count() == 0
    await books.role("receivable", books.accounts["1130"])
    journal = await books.post(with_account("receivable"))
    assert (await books.lines(journal.id))[0][0] == books.accounts["1130"]


async def test_roles_are_validated_and_need_the_whole_company(books: Books) -> None:
    receivable, cash = books.by_type["receivable"], books.by_type["cash_bank"]
    for role, account, reason in (
        ("nonsense", cash, "role_unknown"),
        ("receivable", cash, "role_account_type"),
        ("receivable", books.accounts["1100"], "account_group"),
    ):
        await _refused(books.role(role, account), f"accounting.{reason}")
    elsewhere = await books.setup(books.world.company_y)
    with pytest.raises(RecordReferenceInvalid):
        await books.role("receivable", elsewhere["1130"])
    for role, kinds in ROLE_TYPES.items():
        await books.role(role, books.by_type[next(iter(kinds))])
    await books.role("receivable", receivable)  # tetap sama: boleh diulang
    branch_only = DataScope.from_rows([(books.company, uuid4(), None)])
    async with books.tx(scope=branch_only) as s:
        found = await AccountRoleService(s).roles(books.company)
        assert found["receivable"] == receivable
        with pytest.raises(ScopeDenied):
            await AccountRoleService(s).set_role(books.company, "receivable", receivable)


async def test_a_branch_user_can_post_and_tenants_are_isolated(books: Books) -> None:
    await books.role("receivable", books.accounts["1130"])
    entries = [
        Entry("receivable", debit=money("5")),
        Entry(books.accounts["4100"], credit=money("5")),
    ]
    branch_only = DataScope.from_rows([(books.company, uuid4(), None)])
    async with books.tx(scope=branch_only, company_id=books.world.company_y) as s:
        journal = await JournalService(s).post(books.company, DAY, entries)
    stranger = uuid4()
    for action in ("post", "reverse"):
        with pytest.raises(RecordNotFound):
            async with books.tx(tenant=stranger) as s:
                if action == "post":
                    await JournalService(s).post(books.company, DAY, entries)
                else:
                    await JournalService(s).reverse(journal.id, DAY)
    # Perusahaan di luar cakupan pemanggil: tidak ditemukan.
    only_y = DataScope.from_rows([(books.world.company_y, None, None)])
    with pytest.raises(RecordNotFound):
        async with books.tx(scope=only_y) as s:
            await JournalService(s).post(books.company, DAY, entries)
    assert await books.count() == 1


async def test_one_source_event_is_journaled_once(books: Books) -> None:
    source = Source("sales.invoice", uuid4(), "posted")
    await books.post(source=source)
    with pytest.raises(JournalSourcePosted):
        await books.post(source=source)
    await books.post(source=Source(source.type, source.id, "paid"))

    twin = Source("sales.invoice", uuid4(), "posted")

    async def post(s: AsyncSession) -> None:
        await JournalService(s).post(books.company, DAY, books.sale(), source=twin)

    assert isinstance(await _race(books, post, post), JournalSourcePosted)
    assert await books.count() == 3
    # Yang kalah tidak menghabiskan nomor.
    assert (await books.post()).number == "JU/2026/12/0004"


async def test_rollback_keeps_no_journal_and_no_number(books: Books) -> None:
    with pytest.raises(RuntimeError, match="dokumen gagal"):
        async with books.tx() as s:
            await JournalService(s).post(books.company, DAY, books.sale())
            raise RuntimeError("dokumen gagal")
    assert await books.count() == await books.count("accounting_journal_lines") == 0
    assert (await books.post()).number == "JU/2026/12/0001"


async def test_a_caught_failure_leaves_no_draft_behind(books: Books) -> None:
    """Pemanggil yang menangkap galat lalu commit tidak menyisakan draft yang memegang asalnya."""
    source = Source("sales.invoice", uuid4(), "posted")
    january = date(2027, 1, 5)
    original = await books.post()
    await books.activate_series(active=False)
    async with books.tx() as s:
        with pytest.raises(SeriesUnavailable):
            await JournalService(s).post(books.company, january, books.sale(), source)
        with pytest.raises(SeriesUnavailable):
            await JournalService(s).reverse(original.id, january)
    assert (await books.count(), await books.count("accounting_journal_lines")) == (1, 2)
    await books.activate_series(active=True)
    assert (await books.post(day=january, source=source)).status == "posted"
    assert (await books.reverse(original.id, january)).status == "posted"


async def test_journals_outside_the_scope_look_missing(books: Books) -> None:
    """Keadaan jurnal (sudah dibalik, tanggalnya) tidak bocor ke pengguna perusahaan lain."""
    original = await books.post()
    reversal = await books.reverse(original.id)
    other = DataScope.from_rows([(books.world.company_y, None, None)])
    for journal_id in (original.id, reversal.id):
        async with books.tx(scope=other) as s:
            with pytest.raises(RecordNotFound):
                await JournalService(s).reverse(journal_id, date(2026, 1, 1))


async def test_reversal_rules(books: Books) -> None:
    journal = await books.post(day=date(2026, 12, 10))
    await _refused(books.reverse(journal.id, date(2026, 12, 9)), "accounting.reversal_before_entry")
    with pytest.raises(RecordNotFound):
        await books.reverse(uuid4())
    draft = uuid4()
    async with books.admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO accounting_journals (id, tenant_id, company_id, entry_date) "
                "VALUES (:j, :t, :c, :d)"
            ),
            {"j": draft, "t": books.world.tenant_id, "c": books.company, "d": DAY},
        )
    await _refused(books.reverse(draft), "accounting.journal_not_posted")
    # Akun yang kini nonaktif tetap bisa dibalik.
    await books.edit(books.accounts["1110"], is_inactive=True)
    reversal = await books.reverse(journal.id, date(2026, 12, 10))
    assert (reversal.status, reversal.reversal_of_id) == ("posted", journal.id)
    assert (reversal.source_type, reversal.source_id, reversal.source_event) == (None, None, None)
    with pytest.raises(JournalAlreadyReversed):
        await books.reverse(journal.id)
    await _refused(books.reverse(reversal.id), "accounting.reversal_of_reversal")


async def test_two_reversals_at_once_make_one(books: Books) -> None:
    journal = await books.post()

    async def reverse(s: AsyncSession) -> None:
        await JournalService(s).reverse(journal.id, DAY)

    assert isinstance(await _race(books, reverse, reverse), JournalAlreadyReversed)
    assert await books.count() == 2


async def _close(books: Books, s: AsyncSession) -> None:
    await PeriodService(s).close(books.company, date(2026, 12, 31), expected=None, now=None)


async def test_closed_periods_take_no_journals(books: Books) -> None:
    journal = await books.post(day=date(2026, 11, 5))
    async with books.tx() as s:
        await PeriodService(s).close(books.company, date(2026, 11, 30), expected=None)
    with pytest.raises(PeriodLocked):
        await books.post(day=date(2026, 11, 30))
    with pytest.raises(PeriodLocked):
        await books.reverse(journal.id, date(2026, 11, 30))
    assert (await books.reverse(journal.id, DAY)).entry_date == DAY


async def test_closing_waits_for_posting_in_flight(books: Books) -> None:
    async def post(s: AsyncSession) -> None:
        await JournalService(s).post(books.company, DAY, books.sale())

    assert await _race(books, post, lambda s: _close(books, s)) is None
    assert await books.count() == 1


async def test_posting_waits_for_closing_in_flight(books: Books) -> None:
    async def post(s: AsyncSession) -> None:
        await JournalService(s).post(books.company, DAY, books.sale())

    assert isinstance(await _race(books, lambda s: _close(books, s), post), PeriodLocked)
    assert await books.count() == 0


async def test_accounts_in_use_are_guarded(books: Books) -> None:
    used, drafted = books.accounts["1110"], books.accounts["1120"]
    await books.post()
    draft = uuid4()
    async with books.admin.begin() as conn:
        values = {"j": draft, "t": books.world.tenant_id, "c": books.company, "d": DAY}
        await conn.execute(
            text(
                "INSERT INTO accounting_journals (id, tenant_id, company_id, entry_date) "
                "VALUES (:j, :t, :c, :d)"
            ),
            values,
        )
        await conn.execute(
            text(
                "INSERT INTO accounting_journal_lines (id, tenant_id, company_id, journal_id, "
                "position, account_id, debit) VALUES (gen_random_uuid(), :t, :c, :j, 1, :a, 1)"
            ),
            values | {"a": drafted},
        )
    for account in (used, drafted):
        with pytest.raises(RecordInUse) as caught:
            async with books.tx() as s:
                await books.delete(account, s)
        assert [e["loc"][1] for e in caught.value.errors] == ["accounting_journal_lines"]
        await _refused(
            books.edit(account, account_type="other_current_asset"), "accounting.account_used"
        )
        await _refused(books.edit(account, is_group=True), "accounting.account_used")
        await books.edit(account, name="Nama baru", account_type="cash_bank", is_inactive=True)

    mapped = books.accounts["1130"]
    await books.role("receivable", mapped)
    with pytest.raises(RecordInUse) as caught:
        async with books.tx() as s:
            await books.delete(mapped, s)
    assert [e["loc"][1] for e in caught.value.errors] == ["accounting_account_roles"]
    for values in ({"is_inactive": True}, {"is_group": True}, {"account_type": "inventory"}):
        await _refused(books.edit(mapped, **values), "accounting.account_mapped")
    await books.edit(mapped, name="Piutang")


async def test_deleting_an_account_waits_for_posting_in_flight(books: Books) -> None:
    async def post(s: AsyncSession) -> None:
        await JournalService(s).post(books.company, DAY, books.sale())

    async def delete(s: AsyncSession) -> None:
        await books.delete(books.accounts["1110"], s)

    assert isinstance(await _race(books, post, delete), RecordInUse)


async def test_posting_waits_for_a_deletion_in_flight(books: Books) -> None:
    async def post(s: AsyncSession) -> None:
        await JournalService(s).post(books.company, DAY, books.sale())

    async def delete(s: AsyncSession) -> None:
        await books.delete(books.accounts["1110"], s)

    assert isinstance(await _race(books, delete, post), RecordReferenceInvalid)
    assert await books.count() == 0


async def test_mapping_and_deactivating_do_not_cross(books: Books) -> None:
    account = books.accounts["1130"]

    async def mapping(s: AsyncSession) -> None:
        await AccountRoleService(s).set_role(books.company, "receivable", account)

    async def disable(s: AsyncSession) -> None:
        data = AccountUpdate.model_validate({"is_inactive": True})
        await AccountService(s).update(account, data, expected_version=1)

    result = await _race(books, mapping, disable)
    assert isinstance(result, RecordFieldInvalid)
    assert result.reason == "accounting.account_mapped"
