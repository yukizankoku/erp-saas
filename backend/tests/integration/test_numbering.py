"""Integrasi penomoran dokumen pada skema migrasi, lewat role aplikasi (RLS aktif)."""

import asyncio
from collections.abc import AsyncIterator, Collection, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.framework.errors import RecordNotFound, RecordReferenceInvalid
from app.modules.numbering import service
from app.modules.numbering.errors import (
    InvalidPattern,
    NumberingContextInvalid,
    PatternReused,
    ResetPeriodLocked,
    SeriesBusy,
    SeriesExhausted,
    SeriesExists,
    SeriesUnavailable,
)
from app.modules.numbering.schemas import SeriesCreate, SeriesUpdate
from app.modules.numbering.service import NumberingService
from app.modules.org.schemas import BranchCreate, CompanyCreate
from app.modules.org.services import BranchService, CompanyService, create_tenant
from tests.integration.conftest import APP_TEST_ROLE, unlimited_plan
from tests.integration.test_rls_meta import _alembic_config

Factory = async_sessionmaker[AsyncSession]
DT = datetime


@pytest.fixture(scope="session")
def seq_tables(database_url: str, rls_tables: None) -> Iterator[None]:
    def upgrade(connection: Connection) -> None:
        command.upgrade(_alembic_config(connection), "head")

    async def setup() -> None:
        engine = create_async_engine(database_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(upgrade)
                await conn.execute(text(f"GRANT SELECT ON tenants TO {APP_TEST_ROLE}"))
                await conn.execute(
                    text(
                        "GRANT SELECT, INSERT, UPDATE ON companies, branches, number_series, "
                        f"number_series_counters TO {APP_TEST_ROLE}"
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(setup())
    yield


@pytest.fixture
def factory(session_factory: Factory, seq_tables: None) -> Factory:
    return session_factory


@asynccontextmanager
async def scope(
    factory: Factory, tenant: UUID, *, commit: bool = True
) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        with tenant_context(tenant, user_id=uuid7()):
            yield session
            if commit:
                await session.commit()
            else:
                await session.rollback()


class World:
    def __init__(self, tenant: UUID, company: UUID, branch: UUID) -> None:
        self.tenant, self.company, self.branch = tenant, company, branch


async def make_world(
    admin: AsyncEngine, factory: Factory, *, tz: str = "Asia/Jakarta", branch_tz: str | None = None
) -> World:
    async with AsyncSession(admin) as session:
        tenant = (await create_tenant(session, name="T", slug=f"t-{uuid7().hex}")).id
        await unlimited_plan(session, tenant)
        await session.commit()
    async with scope(factory, tenant) as s:
        company = (
            await CompanyService(s).create(
                CompanyCreate(code="HQ", legal_name="PT Contoh", timezone=tz)
            )
        ).id
        branch = (
            await BranchService(s).create(
                BranchCreate(company_id=company, code="JKT", name="Jakarta", timezone=branch_tz)
            )
        ).id
    return World(tenant, company, branch)


async def add_series(factory: Factory, w: World, **kw: Any) -> UUID:
    data = {"company_id": w.company, "doc_type": "inv", "pattern": "INV/{YYYY}/{SEQ:5}", **kw}
    async with scope(factory, w.tenant) as s:
        return (await NumberingService(s).create_series(SeriesCreate(**data))).id


async def issue(
    factory: Factory, w: World, doc_type: str = "inv", *, commit: bool = True, **kw: Any
) -> str:
    async with scope(factory, w.tenant, commit=commit) as s:
        return await NumberingService(s).next_number(doc_type, w.company, **kw)


async def test_render_branch_company_and_defaults(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(
        factory,
        w,
        doc_type="so",
        pattern="{COMPANY}/SO/{BRANCH}/{YYYY}/{MM}/{SEQ:4}",
        reset_period="monthly",
    )
    at = DT(2026, 12, 4, 3, 0, tzinfo=UTC)
    assert await issue(factory, w, "so", branch_id=w.branch, at=at) == "HQ/SO/JKT/2026/12/0001"
    assert await issue(factory, w, "so", branch_id=w.branch, at=at) == "HQ/SO/JKT/2026/12/0002"
    with pytest.raises(NumberingContextInvalid):  # {BRANCH} tanpa cabang
        await issue(factory, w, "so", at=at)


async def test_50_parallel_transactions_are_unique_and_gapless(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(factory, w, gapless=True)  # belum ada counter: balapan pembuatan periode baru
    at = DT(2026, 12, 4, 3, 0, tzinfo=UTC)
    numbers = await asyncio.gather(*(issue(factory, w, at=at) for _ in range(50)))
    assert sorted(numbers) == [f"INV/2026/{i:05d}" for i in range(1, 51)]


async def test_parallel_new_monthly_period_race(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(factory, w, pattern="N/{YY}{MM}/{SEQ:3}", reset_period="monthly")
    await issue(factory, w, at=DT(2026, 11, 4, tzinfo=UTC))
    numbers = await asyncio.gather(
        *(issue(factory, w, at=DT(2026, 12, 4, 3, tzinfo=UTC)) for _ in range(20))
    )
    assert sorted(numbers) == [f"N/2612/{i:03d}" for i in range(1, 21)]


async def test_rollback_does_not_consume_number(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(factory, w)
    at = DT(2026, 12, 4, 3, tzinfo=UTC)
    assert (
        await issue(factory, w, at=at, commit=False) == "INV/2026/00001"
    )  # rollback (periode baru)
    assert await issue(factory, w, at=at) == "INV/2026/00001"
    assert (
        await issue(factory, w, at=at, commit=False) == "INV/2026/00002"
    )  # rollback (counter ada)
    assert await issue(factory, w, at=at) == "INV/2026/00002"


async def test_waiter_gets_number_released_by_rollback(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(factory, w)
    at = DT(2026, 12, 4, 3, tzinfo=UTC)
    async with scope(factory, w.tenant, commit=False) as holder:
        first = await NumberingService(holder).next_number("inv", w.company, at=at)
        waiter = asyncio.create_task(issue(factory, w, at=at))
        await asyncio.sleep(0.3)
        assert not waiter.done()  # menunggu lock/unique index milik holder
    assert first == "INV/2026/00001"
    assert await asyncio.wait_for(waiter, 10) == "INV/2026/00001"


async def test_monthly_reset_uses_company_timezone(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    jakarta = await make_world(admin_engine, factory, tz="Asia/Jakarta")
    utc = await make_world(admin_engine, factory, tz="UTC")
    for w in (jakarta, utc):
        await add_series(factory, w, pattern="INV/{YYYY}/{MM}/{SEQ:3}", reset_period="monthly")
    before = DT(2026, 12, 31, 16, 59, tzinfo=UTC)  # 23:59 WIB
    after = DT(2026, 12, 31, 17, 0, tzinfo=UTC)  # 00:00 WIB 1 Jan 2027
    assert await issue(factory, jakarta, at=before) == "INV/2026/12/001"
    assert await issue(factory, jakarta, at=before) == "INV/2026/12/002"
    assert await issue(factory, jakarta, at=after) == "INV/2027/01/001"
    assert await issue(factory, utc, at=before) == "INV/2026/12/001"
    assert await issue(factory, utc, at=after) == "INV/2026/12/002"  # UTC masih Desember
    # periode lama tetap berlanjut (kunci per periode)
    assert await issue(factory, jakarta, at=before) == "INV/2026/12/003"


async def test_branch_timezone_overrides_company(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory, tz="Asia/Jakarta", branch_tz="Asia/Jayapura")
    await add_series(factory, w, pattern="{DD}/{SEQ:2}")
    at = DT(2026, 12, 31, 16, 30, tzinfo=UTC)  # WIB 23:30 tgl 31, WIT 01:30 tgl 1
    assert await issue(factory, w, at=at) == "31/01"
    assert await issue(factory, w, branch_id=w.branch, at=at) == "01/02"


async def test_yearly_and_never_reset(admin_engine: AsyncEngine, factory: Factory) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(factory, w, doc_type="y", pattern="Y{YYYY}-{SEQ:3}", reset_period="yearly")
    await add_series(factory, w, doc_type="n", pattern="N-{SEQ:3}", reset_period="never")
    y26, y27 = DT(2026, 6, 1, tzinfo=UTC), DT(2027, 6, 1, tzinfo=UTC)
    assert [await issue(factory, w, "y", at=y26), await issue(factory, w, "y", at=y26)] == [
        "Y2026-001",
        "Y2026-002",
    ]
    assert await issue(factory, w, "y", at=y27) == "Y2027-001"
    assert [await issue(factory, w, "n", at=y26), await issue(factory, w, "n", at=y27)] == [
        "N-001",
        "N-002",
    ]


async def test_series_validation_and_uniqueness(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    for kw in ({"pattern": "{BAD}-{SEQ:3}"}, {"doc_type": "BAD"}, {"reset_period": "monthly"}):
        with pytest.raises(InvalidPattern):
            await add_series(factory, w, **kw)
    sid = await add_series(factory, w)
    with pytest.raises(SeriesExists):  # branch & device NULL dua kali = duplikat
        await add_series(factory, w)
    await add_series(factory, w, branch_id=w.branch)
    await add_series(factory, w, device_id="pos-1")
    with pytest.raises(SeriesExists):
        await add_series(factory, w, device_id="pos-1")
    async with scope(factory, w.tenant) as s:
        svc = NumberingService(s)
        cur = await svc.get_series(sid)
        v0 = cur.version
        with pytest.raises(InvalidPattern):  # pola baru tak cocok dgn reset yang berlaku
            await svc.update_series(
                sid,
                SeriesUpdate(pattern="X-{SEQ:3}", reset_period="yearly"),
                expected_version=cur.version,
            )
        upd = await svc.update_series(
            sid, SeriesUpdate(pattern="I-{SEQ:3}"), expected_version=cur.version
        )
        assert upd.pattern == "I-{SEQ:3}" and upd.version == v0 + 1
    await issue(factory, w)
    async with scope(factory, w.tenant) as s:
        svc = NumberingService(s)
        cur = await svc.get_series(sid)
        with pytest.raises(ResetPeriodLocked):  # sudah menerbitkan nomor
            await svc.update_series(
                sid,
                SeriesUpdate(pattern="Y{YYYY}-{SEQ:3}", reset_period="yearly"),
                expected_version=cur.version,
            )
        off = await svc.deactivate_series(sid, expected_version=cur.version)
        assert off.active is False
    with pytest.raises(SeriesUnavailable):
        await issue(factory, w)


async def test_numbers_in_use_are_skipped(
    admin_engine: AsyncEngine, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kode yang diketik manual tidak boleh membuat penerbitan macet di nomor yang sama."""
    monkeypatch.setattr(service, "SKIP_BATCH", 3)
    monkeypatch.setattr(service, "SKIP_LIMIT", 9)
    w = await make_world(admin_engine, factory)
    await add_series(factory, w, pattern="K{SEQ:3}")
    used = {f"K{n:03d}" for n in (1, 2, 3, 4, 5, 7)}

    async def taken(codes: Collection[str]) -> set[str]:
        return used & set(codes)

    assert await issue(factory, w, taken=taken, commit=False) == "K006"
    assert await issue(factory, w, taken=taken) == "K006"  # rollback mengembalikannya
    assert await issue(factory, w, taken=taken) == "K008"
    assert await issue(factory, w) == "K009"
    used |= {f"K{n:03d}" for n in range(10, 20)}
    with pytest.raises(SeriesExhausted):
        await issue(factory, w, taken=taken)
    used.discard("K019")
    assert await issue(factory, w, taken=taken) == "K019"


async def test_resolution_prefers_device_then_branch(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(factory, w, pattern="C-{SEQ:2}")
    await add_series(factory, w, branch_id=w.branch, pattern="B-{SEQ:2}")
    await add_series(factory, w, device_id="pos-1", pattern="D-{SEQ:2}")
    await add_series(factory, w, branch_id=w.branch, device_id="pos-1", pattern="BD-{SEQ:2}")
    assert await issue(factory, w) == "C-01"
    assert await issue(factory, w, branch_id=w.branch) == "B-01"
    assert await issue(factory, w, device_id="pos-1") == "D-01"
    assert await issue(factory, w, branch_id=w.branch, device_id="pos-1") == "BD-01"
    assert await issue(factory, w, branch_id=w.branch, device_id="pos-9") == "B-02"  # fallback
    with pytest.raises(SeriesUnavailable):
        await issue(factory, w, "tak.ada")


async def test_branch_must_belong_to_company(admin_engine: AsyncEngine, factory: Factory) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(factory, w)
    async with scope(factory, w.tenant) as s:
        other = (await CompanyService(s).create(CompanyCreate(code="B2", legal_name="PT B"))).id
        foreign = (
            await BranchService(s).create(BranchCreate(company_id=other, code="X", name="X"))
        ).id
    with pytest.raises(NumberingContextInvalid):
        await issue(factory, w, branch_id=foreign)
    with pytest.raises(RecordNotFound):
        await issue(factory, w, branch_id=uuid7())


async def test_tenant_isolation(admin_engine: AsyncEngine, factory: Factory) -> None:
    a = await make_world(admin_engine, factory)
    b = await make_world(admin_engine, factory)
    sid = await add_series(factory, a)
    await add_series(factory, b)
    assert (await issue(factory, a)).endswith("00001")
    # Tenant B memakai company/series A: company tak terlihat → 404, bukan nomor.
    async with scope(factory, b.tenant) as s:
        svc = NumberingService(s)
        with pytest.raises(RecordNotFound):
            await svc.next_number("inv", a.company)
        with pytest.raises(RecordNotFound):
            await svc.get_series(sid)
        assert (await svc.list_series()).items[0].tenant_id == b.tenant
        assert len((await svc.list_series()).items) == 1
        # RLS (lapis 2): SQL mentah di tenant B tak melihat apa pun milik A.
        rows = await s.execute(text("SELECT count(*) FROM number_series_counters"))
        assert rows.scalar_one() == 0
    # Counter B tak terpengaruh A.
    assert (await issue(factory, b)).endswith("00001")


async def test_series_audited_counters_not(admin_engine: AsyncEngine, factory: Factory) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(factory, w)
    await issue(factory, w)
    await issue(factory, w)
    async with scope(factory, w.tenant) as s:
        rows = await s.execute(
            text("SELECT entity_type, count(*) FROM audit_log GROUP BY entity_type")
        )
        counts = dict(rows.all())  # type: ignore[arg-type]
    assert counts.get("number_series") == 1
    assert "number_series_counters" not in counts


async def test_naive_datetime_rejected(admin_engine: AsyncEngine, factory: Factory) -> None:
    w = await make_world(admin_engine, factory)
    await add_series(factory, w)
    with pytest.raises(ValueError):
        await issue(factory, w, at=DT(2026, 1, 1))


async def test_update_cannot_bypass_reset_lock_during_first_issue(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    sid = await add_series(factory, w)
    at = DT(2026, 12, 4, 3, tzinfo=UTC)

    async def change() -> None:
        async with scope(factory, w.tenant) as s:
            svc = NumberingService(s)
            cur = await svc.get_series(sid)
            await svc.update_series(
                sid,
                SeriesUpdate(pattern="Y{YYYY}-{SEQ:3}", reset_period="yearly"),
                expected_version=cur.version,
            )

    async with scope(factory, w.tenant) as holder:  # nomor pertama belum commit
        assert await NumberingService(holder).next_number("inv", w.company, at=at)
        task = asyncio.create_task(change())
        await asyncio.sleep(0.3)
        assert not task.done()  # menunggu lock baris seri
    with pytest.raises(ResetPeriodLocked):
        await asyncio.wait_for(task, 10)


async def test_unsafe_org_code_rejected_before_counter_moves(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    async with scope(factory, w.tenant) as s:
        bad = (
            await BranchService(s).create(
                BranchCreate(company_id=w.company, code="A/B", name="Bad")
            )
        ).id
    await add_series(factory, w, pattern="{BRANCH}-{SEQ:3}")
    with pytest.raises(InvalidPattern):
        await issue(factory, w, branch_id=bad)
    assert await issue(factory, w, branch_id=w.branch) == "JKT-001"


async def set_series(factory: Factory, w: World, sid: UUID, **kw: Any) -> None:
    async with scope(factory, w.tenant) as s:
        svc = NumberingService(s)
        cur = await svc.get_series(sid)
        await svc.update_series(sid, SeriesUpdate(**kw), expected_version=cur.version)


async def test_active_scope_only_and_reactivation_conflict(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    old = await add_series(factory, w, pattern="A-{SEQ}")
    await set_series(factory, w, old, active=False)
    new = await add_series(factory, w, pattern="B-{SEQ}")  # nonaktif tak menghalangi
    await add_series(factory, w, pattern="C-{SEQ}", active=False)
    with pytest.raises(SeriesExists):
        await set_series(factory, w, old, active=True)
    await set_series(factory, w, new, active=False)
    await set_series(factory, w, old, active=True)
    assert await issue(factory, w) == "A-1"


async def test_concurrent_activation_leaves_one_active(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    a = await add_series(factory, w, pattern="A-{SEQ}", active=False)
    b = await add_series(factory, w, pattern="B-{SEQ}", active=False)
    results = await asyncio.gather(
        *(set_series(factory, w, sid, active=True) for sid in (a, b)), return_exceptions=True
    )
    assert sorted(type(r).__name__ for r in results) == ["NoneType", "SeriesExists"]


async def test_pattern_reuse_rejected(admin_engine: AsyncEngine, factory: Factory) -> None:
    w = await make_world(admin_engine, factory)
    at = DT(2026, 12, 4, 3, tzinfo=UTC)
    spare = await add_series(factory, w, active=False)  # belum ada counter: boleh sama
    old = await add_series(factory, w)
    assert await issue(factory, w, at=at) == "INV/2026/00001"
    # aktivasi saudara berpola sama setelah yang lain menerbitkan nomor
    await set_series(factory, w, old, active=False)
    with pytest.raises(PatternReused):
        await set_series(factory, w, spare, active=True)
    with pytest.raises(PatternReused):  # buat (aktif maupun tidak)
        await add_series(factory, w, pattern="INV/{YYYY}/{SEQ:9}")
    with pytest.raises(PatternReused):
        await add_series(factory, w, pattern="INV/2026/{SEQ:5}", active=False)
    with pytest.raises(PatternReused):  # ubah pola saudara yang belum punya counter
        await set_series(factory, w, spare, pattern="INV/{YYYY}/{SEQ:3}")
    # alur resmi ganti reset periode: nonaktifkan, buat seri baru dengan pola berbeda
    new = await add_series(factory, w, pattern="INV2/{YYYY}/{SEQ:5}", reset_period="yearly")
    assert await issue(factory, w, at=at) == "INV2/2026/00001"
    with pytest.raises(PatternReused):  # seri ini punya counter, saudaranya juga
        await set_series(factory, w, new, pattern="INV/{YYYY}/{SEQ:5}")
    await set_series(factory, w, new, pattern="INV3/{YYYY}/{SEQ:5}")
    await set_series(factory, w, new, active=False)
    # `spare` berpola sama tetapi belum pernah menerbitkan: `old` boleh aktif lagi dan melanjutkan
    await set_series(factory, w, old, active=True)
    assert await issue(factory, w, at=at) == "INV/2026/00002"
    await set_series(factory, w, old, active=False)
    with pytest.raises(PatternReused):  # dari sisi `spare` tetap ditolak
        await set_series(factory, w, spare, active=True)
    # scope lain (cabang/device) bukan saudara
    await add_series(factory, w, branch_id=w.branch)
    await add_series(factory, w, device_id="pos-1")


async def test_series_of_deleted_branch(admin_engine: AsyncEngine, factory: Factory) -> None:
    w = await make_world(admin_engine, factory)
    sid = await add_series(factory, w, branch_id=w.branch)
    async with admin_engine.begin() as conn:  # hapus cabang tanpa grant cascade gudang
        await conn.execute(
            text("UPDATE branches SET deleted_at = now() WHERE id = :b"), {"b": w.branch}
        )
    await set_series(factory, w, sid, active=False)
    await set_series(factory, w, sid, pattern="Z-{SEQ}", active=False)
    with pytest.raises(RecordReferenceInvalid):
        await set_series(factory, w, sid, active=True)
    async with scope(factory, w.tenant) as s:
        assert (await NumberingService(s).get_series(sid)).pattern == "Z-{SEQ}"


async def test_config_write_times_out_but_issuing_waits(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    w = await make_world(admin_engine, factory)
    sid = await add_series(factory, w)
    async with scope(factory, w.tenant) as holder:  # koneksi 1: nomor belum commit
        await NumberingService(holder).next_number("inv", w.company)
        assert await holder.scalar(text("SHOW lock_timeout")) == "0"
        waiter = asyncio.create_task(issue(factory, w))
        started = asyncio.get_running_loop().time()
        results = await asyncio.gather(  # koneksi lain: ubah dan buat
            set_series(factory, w, sid, gapless=False),
            add_series(factory, w, pattern="Q-{SEQ}", active=False),
            return_exceptions=True,
        )
        assert [type(r) for r in results] == [SeriesBusy, SeriesBusy]
        assert 2.5 < asyncio.get_running_loop().time() - started < 10
        assert not waiter.done()  # penerbitan tetap menunggu melewati 3 detik
    assert (await asyncio.wait_for(waiter, 10)).endswith("00002")
    await set_series(factory, w, sid, gapless=False)


async def test_config_writes_on_empty_scope_are_serialized(
    admin_engine: AsyncEngine, factory: Factory
) -> None:
    """Tanpa baris untuk dikunci, pembuatan kedua tetap menunggu yang pertama."""
    w = await make_world(admin_engine, factory)
    async with scope(factory, w.tenant) as first:
        await NumberingService(first).create_series(
            SeriesCreate(company_id=w.company, doc_type="inv", pattern="P-{SEQ}", active=False)
        )
        with pytest.raises(SeriesBusy):
            await add_series(factory, w, pattern="Q-{SEQ}", active=False)
