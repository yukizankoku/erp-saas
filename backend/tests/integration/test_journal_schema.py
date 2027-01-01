# ruff: noqa: F811
"""Jurnal di database: trigger, batasan, dan isolasi tenant lewat SQL langsung (#425, ACC-02)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.core.tenancy.context import tenant_context
from app.framework.recycle import violation
from app.modules.accounting.models import Journal, JournalLine
from tests.integration.test_audit_migration import _config, clean_db  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

LOCKED = "accounting_journal_posted_locked"
POST = (
    "UPDATE accounting_journals SET status = 'posted', number = :n, posted_at = now(), "
    "version = version + 1, updated_at = now() WHERE id = :j"
)
LINE = (
    "INSERT INTO accounting_journal_lines "
    "(id, tenant_id, company_id, journal_id, position, account_id, debit, credit) "
    "VALUES (gen_random_uuid(), :t, :c, :j, 1, :a, :d, :k)"
)


@dataclass
class Ledger:
    """Satu perusahaan dengan akun kas, pendapatan, dan satu akun kelompok."""

    engine: AsyncEngine
    tenant: UUID = field(default_factory=uuid4)
    company: UUID = field(default_factory=uuid4)
    cash: UUID = field(default_factory=uuid4)
    sales: UUID = field(default_factory=uuid4)
    group: UUID = field(default_factory=uuid4)

    @asynccontextmanager
    async def begin(self, **options: Any) -> AsyncIterator[AsyncConnection]:
        async with self.engine.connect() as conn:
            if options:
                await conn.execution_options(**options)
            async with conn.begin():
                await conn.execute(
                    text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(self.tenant)}
                )
                yield conn

    async def seed(self, admin: AsyncEngine) -> None:
        owner = {"t": self.tenant, "c": self.company}
        async with admin.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO tenants (id, name, slug) VALUES (:t, 'Uji', :s) "
                    "ON CONFLICT (id) DO NOTHING"
                ),
                {"t": self.tenant, "s": f"t-{self.tenant.hex}"},
            )
            await conn.execute(
                text(
                    "INSERT INTO companies (id, tenant_id, code, legal_name, functional_currency, "
                    "timezone, default_language, fiscal_year_start_month) "
                    "VALUES (:c, :t, :code, 'PT Satu', 'IDR', 'Asia/Jakarta', 'id', 1)"
                ),
                owner | {"code": self.company.hex[:8]},
            )
            await conn.execute(
                text(
                    "INSERT INTO accounting_accounts "
                    "(id, tenant_id, company_id, code, name, account_type, is_group) "
                    "VALUES (:cash, :t, :c, '1-1', 'Kas', 'cash_bank', false), "
                    "(:sales, :t, :c, '4-1', 'Penjualan', 'revenue', false), "
                    "(:group, :t, :c, '1-0', 'Aset', 'cash_bank', true)"
                ),
                owner | {"cash": self.cash, "sales": self.sales, "group": self.group},
            )

    async def journal(self, conn: AsyncConnection, *lines: tuple[UUID, str, str], **v: Any) -> UUID:
        values = {"id": uuid4(), "tenant_id": self.tenant, "company_id": self.company} | v
        values.setdefault("entry_date", date(2026, 12, 1))
        names = ", ".join(values)
        marks = ", ".join(f":{n}" for n in values)
        await conn.execute(
            text(f"INSERT INTO accounting_journals ({names}) VALUES ({marks})"),  # noqa: S608
            values,
        )
        journal: UUID = values["id"]
        for account, debit, credit in lines:
            await self.line(conn, journal, account, debit, credit)
        return journal

    async def line(
        self, conn: AsyncConnection, journal: UUID, account: UUID, debit: str, credit: str
    ) -> None:
        values = {"t": self.tenant, "c": self.company, "j": journal, "a": account}
        await conn.execute(text(LINE), values | {"d": Decimal(debit), "k": Decimal(credit)})

    async def post(self, conn: AsyncConnection, journal: UUID, number: str | None = None) -> None:
        await conn.execute(text(POST), {"j": journal, "n": number or str(journal)})

    def sale(self, amount: str = "100.0000") -> tuple[tuple[UUID, str, str], ...]:
        return (self.cash, amount, "0"), (self.sales, "0", amount)

    async def posted(self, conn: AsyncConnection, **values: Any) -> UUID:
        journal = await self.journal(conn, *self.sale(), **values)
        await self.post(conn, journal)
        return journal


@pytest.fixture(params=["app", "owner"])
async def ledger(
    request: pytest.FixtureRequest, admin_engine: AsyncEngine, app_engine: AsyncEngine,
    org_tables: None,
) -> Ledger:  # fmt: skip
    """`app`: hak sama persis dengan `app_runtime`, di bawah RLS. `owner`: melewati RLS."""
    found = Ledger(app_engine if request.param == "app" else admin_engine)
    await found.seed(admin_engine)
    return found


@asynccontextmanager
async def refused(conn: AsyncConnection, constraint: str) -> AsyncIterator[None]:
    """Ditolak dengan nama constraint ini; transaksinya tetap bisa dipakai."""
    with pytest.raises(IntegrityError) as caught:
        async with conn.begin_nested():
            yield
    assert violation(caught.value, "constraint_name") == constraint


async def _status(conn: AsyncConnection, journal: UUID) -> str | None:
    found: str | None = await conn.scalar(
        text("SELECT status FROM accounting_journals WHERE id = :j"), {"j": journal}
    )
    return found


async def test_only_a_complete_balanced_draft_can_be_posted(ledger: Ledger) -> None:
    async with ledger.begin() as conn:
        async with refused(conn, "accounting_journal_insert_draft"):
            await ledger.journal(conn, status="posted", number="J", posted_at=datetime.now(UTC))

        journal = await ledger.journal(conn)
        async with refused(conn, "accounting_journal_min_lines"):
            await ledger.post(conn, journal)
        await ledger.line(conn, journal, ledger.cash, "100", "0")
        async with refused(conn, "accounting_journal_min_lines"):
            await ledger.post(conn, journal)
        await ledger.line(conn, journal, ledger.sales, "0", "99.9999")
        async with refused(conn, "accounting_journal_balanced"):
            await ledger.post(conn, journal)
        await ledger.line(conn, journal, ledger.sales, "0", "0.0001")
        # Baris yang terhapus tidak dihitung.
        await ledger.line(conn, journal, ledger.cash, "5", "0")
        await conn.execute(
            text(
                "UPDATE accounting_journal_lines SET deleted_at = now() "
                "WHERE journal_id = :j AND debit = 5"
            ),
            {"j": journal},
        )
        await ledger.post(conn, journal)
        assert await _status(conn, journal) == "posted"

        grouped = await ledger.journal(conn, (ledger.group, "1", "0"), (ledger.sales, "0", "1"))
        async with refused(conn, "accounting_journal_group_account"):
            await ledger.post(conn, grouped)

        # Terposting selalu bernomor dan bertanggal posting; draft tidak pernah bernomor.
        draft = await ledger.journal(conn, *ledger.sale())
        for change in ("status = 'posted'", "status = 'posted', number = 'X'", "number = 'X'"):
            async with refused(conn, "ck_accounting_journals_posted_fields"):
                await conn.execute(
                    text(f"UPDATE accounting_journals SET {change} WHERE id = :j"),  # noqa: S608
                    {"j": draft},
                )


@pytest.mark.parametrize(
    "change",
    [
        "memo = 'x'", "entry_date = '2026-01-01'", "number = 'X'", "version = version + 1",
        "updated_at = now()", "deleted_at = now()", "custom_fields = '{}'", "id = id",
        "status = 'draft', number = NULL, posted_at = NULL",
    ],
)  # fmt: skip
async def test_a_posted_journal_never_changes(ledger: Ledger, change: str) -> None:
    async with ledger.begin() as conn:
        journal = await ledger.posted(conn)
        async with refused(conn, LOCKED):
            await conn.execute(
                text(f"UPDATE accounting_journals SET {change} WHERE id = :j"),  # noqa: S608
                {"j": journal},
            )


async def test_lines_of_a_posted_journal_are_locked_and_never_move(ledger: Ledger) -> None:
    async with ledger.begin() as conn:
        posted = await ledger.posted(conn)
        draft = await ledger.journal(conn, *ledger.sale())
        of = "WHERE journal_id = :j"
        async with refused(conn, LOCKED):
            await ledger.line(conn, posted, ledger.cash, "1", "0")
        for change in ("description = 'x'", "deleted_at = now()", "debit = debit + 1"):
            async with refused(conn, LOCKED):
                await conn.execute(
                    text(f"UPDATE accounting_journal_lines SET {change} {of}"),  # noqa: S608
                    {"j": posted},
                )
        move = text(f"UPDATE accounting_journal_lines SET journal_id = :to {of}")  # noqa: S608
        for source, target, name in (
            (posted, draft, LOCKED),
            (draft, posted, "accounting_journal_line_move"),
        ):
            async with refused(conn, name):
                await conn.execute(move, {"j": source, "to": target})
        # Draft-nya sendiri tetap bisa disunting.
        await conn.execute(
            text(f"UPDATE accounting_journal_lines SET description = 'x' {of}"),  # noqa: S608
            {"j": draft},
        )


async def test_posting_and_adding_a_line_in_one_statement_is_refused(ledger: Ledger) -> None:
    async with ledger.begin() as conn:
        journal = await ledger.journal(conn, *ledger.sale())
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await conn.execute(
                    text(f"WITH added AS ({LINE}) {POST}"),
                    {"t": ledger.tenant, "c": ledger.company, "j": journal, "n": "J",
                     "a": ledger.cash, "d": Decimal(1), "k": Decimal(0)},
                )  # fmt: skip
        assert await _status(conn, journal) == "draft"


async def test_nobody_deletes_journals(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, org_tables: None
) -> None:
    """Role aplikasi tanpa hak DELETE/TRUNCATE; owner hanya bisa menghapus draft."""
    owner, app = Ledger(admin_engine), Ledger(app_engine)
    await owner.seed(admin_engine)
    async with owner.begin() as conn:
        posted = await owner.posted(conn)
        draft = await owner.journal(conn, *owner.sale())
        for table, column in (
            ("accounting_journal_lines", "journal_id"),
            ("accounting_journals", "id"),
        ):
            sql = text(f"DELETE FROM {table} WHERE {column} = :j")  # noqa: S608
            async with refused(conn, LOCKED):
                await conn.execute(sql, {"j": posted})
            await conn.execute(sql, {"j": draft})
        assert await _status(conn, draft) is None
    async with app.begin() as conn:
        for table in ("journals", "journal_lines", "account_roles"):
            for verb in ("DELETE FROM", "TRUNCATE"):
                with pytest.raises(DBAPIError, match="permission denied"):
                    async with conn.begin_nested():
                        await conn.execute(text(f"{verb} accounting_{table}"))


async def _blocked(admin: AsyncEngine, task: asyncio.Task[None]) -> None:
    """Sampai `task` benar-benar menunggu kunci transaksi lain."""
    sql = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND wait_event_type = 'Lock' AND query LIKE '%accounting_%'"
    )
    for _ in range(250):
        async with admin.connect() as conn:
            if await conn.scalar(sql):
                return
        assert not task.done(), "tidak menunggu kunci"
        await asyncio.sleep(0.02)
    pytest.fail("tidak menunggu kunci")


async def _race(
    ledger: Ledger, admin: AsyncEngine, first: Any, second: Any, journal: UUID
) -> BaseException | None:
    """`first` berjalan tanpa commit, `second` menyusul dan harus menunggu; kembalikan galatnya."""

    async def follow() -> None:
        async with ledger.begin() as conn:
            await second(conn, journal)

    async with ledger.begin() as conn:
        await first(conn, journal)
        task = asyncio.create_task(follow())
        await _blocked(admin, task)
    [result] = await asyncio.gather(task, return_exceptions=True)
    return result


async def test_posting_waits_for_a_concurrent_line_and_counts_it(
    ledger: Ledger, admin_engine: AsyncEngine
) -> None:
    async def add(conn: AsyncConnection, journal: UUID) -> None:
        await ledger.line(conn, journal, ledger.cash, "7", "0")

    async with ledger.begin() as conn:
        journal = await ledger.journal(conn, *ledger.sale())
    error = await _race(ledger, admin_engine, add, ledger.post, journal)
    assert isinstance(error, IntegrityError)
    assert violation(error, "constraint_name") == "accounting_journal_balanced"

    async with ledger.begin() as conn:
        journal = await ledger.journal(conn, *ledger.sale())
    error = await _race(ledger, admin_engine, ledger.post, add, journal)
    assert isinstance(error, IntegrityError)
    assert violation(error, "constraint_name") == LOCKED
    async with ledger.begin() as conn:
        assert await _status(conn, journal) == "posted"


async def test_posting_waits_for_an_account_that_becomes_a_group(
    ledger: Ledger, admin_engine: AsyncEngine
) -> None:
    async def regroup(conn: AsyncConnection, journal: UUID) -> None:
        await conn.execute(
            text("UPDATE accounting_accounts SET is_group = true WHERE id = :a"),
            {"a": ledger.cash},
        )

    async with ledger.begin() as conn:
        journal = await ledger.journal(conn, *ledger.sale())
    error = await _race(ledger, admin_engine, regroup, ledger.post, journal)
    assert isinstance(error, IntegrityError)
    assert violation(error, "constraint_name") == "accounting_journal_group_account"


async def test_posting_needs_a_fresh_snapshot(ledger: Ledger) -> None:
    """Snapshot REPEATABLE READ tidak memuat baris yang disimpan sesudahnya."""
    async with ledger.begin() as conn:
        journal = await ledger.journal(conn, *ledger.sale())
    async with ledger.begin(isolation_level="REPEATABLE READ") as old:
        assert await _status(old, journal) == "draft"
        async with ledger.begin() as conn:
            await ledger.line(conn, journal, ledger.cash, "7", "0")
        async with refused(old, "accounting_journal_read_committed"):
            await ledger.post(old, journal)


async def test_sources_numbers_and_reversals_are_unique(ledger: Ledger) -> None:
    source = {"source_type": "sales.invoice", "source_id": uuid4(), "source_event": "posted"}
    async with ledger.begin() as conn:
        original = await ledger.posted(conn, **source)
        async with refused(conn, "uq_accounting_journals_source"):
            await ledger.journal(conn, **source)
        await ledger.journal(conn, **(source | {"source_event": "paid"}))
        for missing in source:
            async with refused(conn, "ck_accounting_journals_source_complete"):
                await ledger.journal(conn, **(source | {missing: None}))

        again = await ledger.journal(conn, *ledger.sale())
        async with refused(conn, "uq_accounting_journals_number"):
            await ledger.post(conn, again, number=str(original))

        await ledger.journal(conn, reversal_of_id=original)
        async with refused(conn, "uq_accounting_journals_reversal_of"):
            await ledger.journal(conn, reversal_of_id=original)
        own = uuid4()
        async with refused(conn, "ck_accounting_journals_not_own_reversal"):
            await ledger.journal(conn, id=own, reversal_of_id=own)


@pytest.mark.parametrize(
    ("debit", "credit"), [("0", "0"), ("1", "1"), ("-1", "0"), ("1", "-1"), ("NaN", "0")]
)
async def test_a_line_has_exactly_one_positive_side(
    ledger: Ledger, debit: str, credit: str
) -> None:
    async with ledger.begin() as conn:
        journal = await ledger.journal(conn)
        async with refused(conn, "ck_accounting_journal_lines_one_side"):
            await ledger.line(conn, journal, ledger.cash, debit, credit)


async def test_accounts_of_another_company_are_refused(
    ledger: Ledger, admin_engine: AsyncEngine
) -> None:
    other = Ledger(admin_engine, tenant=ledger.tenant)
    await other.seed(admin_engine)
    role = text(
        "INSERT INTO accounting_account_roles (id, tenant_id, company_id, role, account_id) "
        "VALUES (gen_random_uuid(), :t, :c, :r, :a)"
    )
    ours = {"t": ledger.tenant, "c": ledger.company, "r": "receivable", "a": ledger.cash}
    async with ledger.begin() as conn:
        journal = await ledger.journal(conn)
        async with refused(conn, "fk_accounting_journal_lines_account_id"):
            await ledger.line(conn, journal, other.cash, "1", "0")
        async with refused(conn, "fk_accounting_account_roles_account_id"):
            await conn.execute(role, ours | {"a": other.cash})
        await conn.execute(role, ours)
        async with refused(conn, "uq_accounting_account_roles_role"):
            await conn.execute(role, ours)
        for name in ("Receivable", "", "a b"):
            async with refused(conn, "ck_accounting_account_roles_role"):
                await conn.execute(role, ours | {"r": name})


async def test_other_tenants_journals_are_invisible(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, org_tables: None
) -> None:
    ours, theirs = Ledger(app_engine), Ledger(app_engine)
    await ours.seed(admin_engine)
    await theirs.seed(admin_engine)
    async with theirs.begin() as conn:
        draft = await theirs.journal(conn, *theirs.sale())
        await conn.execute(
            text(
                "INSERT INTO accounting_account_roles (id, tenant_id, company_id, role, account_id)"
                " VALUES (gen_random_uuid(), :t, :c, 'receivable', :a)"
            ),
            {"t": theirs.tenant, "c": theirs.company, "a": theirs.cash},
        )
    async with ours.begin() as conn:
        for table in ("journals", "journal_lines", "account_roles"):
            count = text(f"SELECT count(*) FROM accounting_{table}")  # noqa: S608
            assert await conn.scalar(count) == 0, table
        result = await conn.execute(text(POST), {"j": draft, "n": "X"})
        assert result.rowcount == 0
        # Trigger pun tidak melihat jurnal tenant lain, dengan tenant_id milik siapa pun.
        for book in (ours, theirs):
            async with refused(conn, "fk_accounting_journal_lines_journal_id"):
                await book.line(conn, draft, book.cash, "1", "0")
        with pytest.raises(DBAPIError, match="row-level security"):
            async with conn.begin_nested():
                await theirs.journal(conn)


async def test_the_orm_posts_a_saved_draft(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, org_tables: None
) -> None:
    """Jalur service: draft dan barisnya di-flush, lalu satu UPDATE yang juga menaikkan versi."""
    book = Ledger(app_engine)
    await book.seed(admin_engine)
    async with AsyncSession(app_engine, expire_on_commit=False) as session:
        with tenant_context(book.tenant):
            journal = Journal(id=uuid4(), company_id=book.company, entry_date=date(2026, 12, 1))
            session.add(journal)
            session.add_all(
                JournalLine(
                    company_id=book.company, journal_id=journal.id, position=i, account_id=account,
                    debit=Decimal(debit), credit=Decimal(credit),
                )
                for i, (account, debit, credit) in enumerate(book.sale())
            )  # fmt: skip
            await session.flush()
            journal.status, journal.number = "posted", "JU-1"
            journal.posted_at = datetime.now(UTC)
            await session.commit()
            assert (journal.status, journal.version) == ("posted", 2)


async def test_migration_removes_its_triggers_and_functions(
    clean_db: AsyncEngine,
) -> None:
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    left = text(
        "SELECT (SELECT count(*) FROM pg_proc WHERE proname LIKE 'accounting\\_guard%'), "
        "(SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'accounting\\_%guard'), "
        "(SELECT count(*) FROM pg_class WHERE relkind = 'r' AND (relname LIKE "
        "'accounting\\_journal%' OR relname = 'accounting_account_roles'))"
    )
    book = Ledger(clean_db)
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "0040")
        assert tuple((await conn.execute(left)).one()) == (2, 2, 3)
    await book.seed(clean_db)
    async with book.begin() as conn:
        await book.posted(conn)  # jurnal terposting pun tidak menahan downgrade
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0039")
        assert tuple((await conn.execute(left)).one()) == (0, 0, 0)
        await conn.run_sync(run, command.upgrade, "0040")
        assert tuple((await conn.execute(left)).one()) == (2, 2, 3)
