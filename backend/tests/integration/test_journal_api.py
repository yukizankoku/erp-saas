# ruff: noqa: F811
"""API jurnal manual dan pemetaan peran akun (#425, ACC-02/ACC-03, ADR 0024)."""

import asyncio
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.framework.errors import PeriodLocked, RecordPostedLocked, VersionConflict
from app.modules.accounting.journal_schemas import JournalUpdate
from app.modules.accounting.journal_service import Source
from app.modules.accounting.manual_journal_service import ManualJournalService
from app.modules.accounting.period_service import PeriodService
from app.modules.iam.services import ScopeSpec
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_contacts import _branch
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_journal_service import Books, _race, books  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _code, _member, _owner, factory  # noqa: F401
from tests.integration.test_products import _invalid, _marked

API = "/api/v1/accounting"
URL = f"{API}/journals"
DAY = "2026-12-15"


def _errors(r: httpx.Response) -> tuple[int, list[tuple[tuple[str, ...], str]]]:
    return r.status_code, [(tuple(e["loc"][1:]), e["code"]) for e in r.json()["errors"]]


def _if(headers: dict[str, str], version: int) -> dict[str, str]:
    return headers | {"If-Match": f'"{version}"'}


class Api:
    def __init__(self, client: httpx.AsyncClient, headers: dict[str, str], books: Books) -> None:
        self.client, self.headers, self.books = client, headers, books

    def line(self, code: str, **values: str) -> dict[str, str]:
        return {"account_id": str(self.books.accounts[code])} | values

    def pair(self, amount: str = "100") -> list[dict[str, str]]:
        return [self.line("1110", debit=amount), self.line("4100", credit=amount)]

    async def create(self, **values: Any) -> httpx.Response:
        body: dict[str, Any] = {"company_id": str(self.books.company), "entry_date": DAY}
        body["lines"] = self.pair()
        return await self.client.post(URL, headers=self.headers, json=body | values)

    async def draft(self, **values: Any) -> dict[str, Any]:
        r = await self.create(**values)
        assert r.status_code == 201, r.text
        return dict(r.json())

    async def get(self, journal_id: str) -> httpx.Response:
        return await self.client.get(f"{URL}/{journal_id}", headers=self.headers)

    async def patch(self, journal: dict[str, Any], **values: Any) -> httpx.Response:
        headers = _if(self.headers, journal["version"])
        return await self.client.patch(f"{URL}/{journal['id']}", headers=headers, json=values)

    async def delete(self, journal: dict[str, Any]) -> httpx.Response:
        headers = _if(self.headers, journal["version"])
        return await self.client.delete(f"{URL}/{journal['id']}", headers=headers)

    async def post(self, journal: dict[str, Any]) -> httpx.Response:
        headers = _if(self.headers, journal["version"])
        return await self.client.post(f"{URL}/{journal['id']}/post", headers=headers)

    async def reverse(self, journal_id: str, **values: Any) -> httpx.Response:
        body = {"on": DAY, "reason": "Salah akun"} | values
        return await self.client.post(
            f"{URL}/{journal_id}/reverse", headers=self.headers, json=body
        )


@pytest.fixture
async def granted(admin_engine: AsyncEngine, factory: Factory, att_tables: None) -> None:
    """Supaya modul ini bisa berjalan sendirian: tanpa ini haknya menumpang dari modul uji lain."""
    tables = (
        "accounting_accounts",
        "accounting_journals",
        "accounting_journal_lines",
        "accounting_account_roles",
        "accounting_period_locks",
        "number_series",
        "number_series_counters",
        "tenant_modules",
    )
    async with admin_engine.begin() as conn:
        grant = f"GRANT SELECT, INSERT, UPDATE ON {', '.join(tables)} TO {APP_TEST_ROLE}"
        await conn.execute(text(grant))


@pytest.fixture
async def api(
    granted: None, app: Any, client: httpx.AsyncClient,
    admin_engine: AsyncEngine, world: World, books: Books,
) -> Api:  # fmt: skip
    return Api(client, await _owner(app, client, admin_engine, world), books)


async def test_a_draft_is_edited_posted_and_reversed(api: Api) -> None:
    created = await api.create(memo="Koreksi kas", lines=[api.line("1110", debit="150000.5")])
    assert created.status_code == 201, created.text
    draft = created.json()
    assert (draft["status"], draft["number"], draft["version"]) == ("draft", None, 1)
    assert created.headers["etag"] == '"1"'
    (first,) = draft["lines"]
    assert (first["debit"], first["account_id_label"][:4]) == ("150000.5000", "1110")

    # Draft boleh tidak seimbang; memposting tidak.
    assert _errors(await api.post(draft)) == (422, [(("lines",), "accounting.entries_too_few")])
    lines = [first | {"description": "Setoran"}, api.line("4100", credit="1")]
    for line in lines:
        line.pop("account_id_label", None)
    patched = await api.patch(draft, lines=lines)
    assert patched.status_code == 200, patched.text
    second = patched.json()
    assert (second["version"], second["lines"][0]["id"]) == (2, first["id"])
    assert _errors(await api.post(second)) == (422, [(("lines",), "accounting.unbalanced")])
    assert _code(await api.patch(draft, memo="Basi")) == (409, "record.version_conflict")
    assert _code(await api.post(draft)) == (409, "record.version_conflict")
    missing = await api.client.post(f"{URL}/{draft['id']}/post", headers=api.headers)
    assert missing.status_code == 428

    # `lines` = keadaan akhir lengkap; PATCH tanpa `lines` tidak menyentuhnya.
    keep = {k: v for k, v in second["lines"][0].items() if k != "account_id_label"}
    third = (await api.patch(second, lines=[keep, api.line("4100", credit="150000.5")])).json()
    assert [x["credit"] for x in third["lines"]] == ["0.0000", "150000.5000"]
    fourth = (await api.patch(third, memo=None)).json()
    assert (fourth["memo"], fourth["lines"]) == (None, third["lines"])
    assert (await api.patch(fourth, memo=None)).json()["version"] == fourth["version"]

    posted = await api.post(fourth)
    assert posted.status_code == 200, posted.text
    journal = posted.json()
    assert (journal["status"], journal["number"]) == ("posted", "JU/2026/12/0001")
    for refused in (
        await api.patch(journal, memo="x"),
        await api.patch(journal, lines=[]),
        await api.delete(journal),
        await api.post(journal),
    ):
        assert _code(refused) == (422, "record.posted_locked")

    early = await api.reverse(journal["id"], on="2026-12-14")
    assert _marked(early) == _invalid("on", "accounting.reversal_before_entry")
    assert (await api.reverse(journal["id"], reason="  ")).status_code == 422
    reversed_ = await api.reverse(journal["id"])
    assert reversed_.status_code == 201, reversed_.text
    reversal = reversed_.json()
    assert (reversal["reversal_of_id"], reversal["memo"]) == (journal["id"], "Salah akun")
    assert [x["debit"] for x in reversal["lines"]] == ["0.0000", "150000.5000"]
    assert (await api.get(journal["id"])).json()["reversed_by_id"] == reversal["id"]
    assert _code(await api.reverse(journal["id"])) == (409, "accounting.already_reversed")
    again = await api.reverse(reversal["id"])
    assert _marked(again) == _invalid("journal_id", "accounting.reversal_of_reversal")


async def test_drafts_are_listed_filtered_and_deleted(api: Api) -> None:
    old = await api.draft(entry_date="2026-11-01", memo="Sewa gudang")
    new = await api.draft()
    unposted = await api.reverse(new["id"])
    assert _marked(unposted) == _invalid("journal_id", "accounting.journal_not_posted")

    async def listed(**params: str) -> list[str]:
        r = await api.client.get(URL, headers=api.headers, params=params)
        assert r.status_code == 200, r.text
        assert all("lines" not in item for item in r.json()["items"])
        return [item["id"] for item in r.json()["items"]]

    assert await listed() == [new["id"], old["id"]]
    assert await listed(sort="entry_date") == [old["id"], new["id"]]
    assert await listed(q="gudang") == [old["id"]]
    assert await listed(**{"filter[entry_date][lt]": "2026-12-01"}) == [old["id"]]
    assert await listed(**{"filter[status][eq]": "posted"}) == []
    assert await listed(company_id=str(uuid4())) == []

    assert (await api.delete(new)).status_code == 204
    assert (await api.get(new["id"])).status_code == 404
    assert await listed() == [old["id"]]
    sql = (
        "SELECT count(*) AS n FROM accounting_journal_lines "
        "WHERE journal_id = :j AND deleted_at IS NOT NULL"
    )
    assert (await api.books.sql(sql, j=UUID(new["id"])))[0].n == 2


async def test_bad_lines_are_refused_by_position(api: Api) -> None:
    books, world = api.books, api.books.world
    group = books.accounts["1100"]
    other = await books.setup(world.company_y)
    async with books.tx() as s:
        await s.execute(
            text("UPDATE accounting_accounts SET is_inactive = true WHERE id = :i"),
            {"i": books.accounts["1130"]},
        )
    for unknown in (str(uuid4()), str(other["1110"])):
        r = await api.create(lines=[api.line("1110", debit="1"), {"account_id": unknown}])
        assert _errors(r) == (422, [(("lines", "1", "account_id"), "record.reference_invalid")])
    r = await api.create(
        lines=[
            api.line("1110", debit="1", credit="1"),
            {"account_id": str(group), "debit": "1"},
            api.line("1130", credit="1"),
            api.line("1110"),
        ]
    )
    assert _errors(r) == (
        422,
        [
            (("lines", "0"), "accounting.amount_invalid"),
            (("lines", "1", "account_id"), "accounting.account_group"),
            (("lines", "2", "account_id"), "accounting.account_inactive"),
            (("lines", "3"), "accounting.amount_invalid"),
        ],
    )
    for bad in ("-1", "0.00001", 1.5):
        assert (await api.create(lines=[api.line("1110") | {"debit": bad}])).status_code == 422
    # Asal, status, nomor, dan pembalikan bukan isian klien.
    for field in ("status", "number", "source_type", "source_id", "reversal_of_id", "posted_at"):
        assert (await api.create(**{field: str(uuid4())})).status_code == 422, field
    assert await books.count() == 0

    draft = await api.draft()
    unknown_line = await api.patch(
        draft, lines=[api.line("1110", debit="1") | {"id": str(uuid4())}]
    )
    assert _errors(unknown_line) == (422, [(("lines", "0", "id"), "record.line_unknown")])
    assert (await api.patch(draft, lines=None)).status_code == 422
    assert (await api.patch(draft, status="posted")).status_code == 422


async def test_accounts_used_by_drafts_are_protected(api: Api) -> None:
    draft = await api.draft()
    account = api.books.accounts["1110"]
    row = await api.client.get(f"{API}/accounts/{account}", headers=api.headers)
    headers = _if(api.headers, row.json()["version"])
    url = f"{API}/accounts/{account}"
    assert _code(await api.client.delete(url, headers=headers)) == (409, "record.in_use")

    # Dinonaktifkan sesudahnya: draft masih bisa disunting, tetapi tidak bisa diposting.
    off = await api.client.patch(url, headers=headers, json={"is_inactive": True})
    assert off.status_code == 200, off.text
    edited = await api.patch(draft, memo="Tetap bisa")
    assert edited.status_code == 200, edited.text
    assert _errors(await api.post(edited.json())) == (
        422,
        [(("lines", "0", "account_id"), "accounting.account_inactive")],
    )


async def test_journals_of_other_modules_are_read_only(api: Api) -> None:
    source = Source("sales.invoice", uuid4(), "posted")
    journal = await api.books.post(source=source)
    seen = (await api.get(str(journal.id))).json()
    assert (seen["source_type"], seen["source_id"]) == (source.type, str(source.id))
    assert _code(await api.patch(seen, memo="x")) == (422, "record.posted_locked")
    assert _code(await api.delete(seen)) == (422, "record.posted_locked")
    refused = await api.reverse(seen["id"])
    assert _marked(refused) == _invalid("journal_id", "accounting.journal_has_source")


async def test_posting_needs_an_open_period_and_a_number_series(api: Api) -> None:
    draft = await api.draft()
    types = await api.client.get("/api/v1/numbering/doc-types", headers=api.headers)
    assert "accounting.journal" in types.json()["items"]
    await api.books.activate_series(active=False)
    missing = await api.post(draft)
    assert _code(missing) == (422, "accounting.series_missing")
    assert missing.json()["details"] == {"doc_type": "accounting.journal"}
    assert (await api.get(draft["id"])).json()["status"] == "draft"
    await api.books.activate_series(active=True)
    # Tanggal uji "hari ini" dibuat tetap: penutupan dilakukan per Desember 2026.
    async with api.books.tx() as s:
        await PeriodService(s).close(
            api.books.company,
            date(2026, 12, 31),
            expected=None,
            now=datetime(2027, 1, 2, tzinfo=UTC),
        )
    locked = await api.post(draft)
    assert _code(locked) == (409, "accounting.period_locked")


async def test_each_action_has_its_own_permission(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, api: Api
) -> None:
    async def member(*actions: str) -> Api:
        codes = [f"accounting.journal.{a}" for a in actions]
        # Cakupan seluruh perusahaan, bukan satu cabang.
        headers = await _member(
            app, client, admin_engine, world, codes, [ScopeSpec(company_id=world.company_x)]
        )
        return Api(client, headers, api.books)

    draft = await api.draft()
    viewer = await member("view")
    assert (await viewer.get(draft["id"])).status_code == 200
    for denied in (
        await viewer.create(),
        await viewer.patch(draft, memo="x"),
        await viewer.delete(draft),
        await viewer.post(draft),
    ):
        assert denied.status_code == 403
    clerk = await member("view", "create", "edit")
    own = await clerk.draft()
    assert (await clerk.post(own)).status_code == 403
    assert (await clerk.delete(own)).status_code == 403
    poster = await member("view", "approve")
    assert (await poster.patch(own, memo="x")).status_code == 403
    posted = await poster.post(own)
    assert posted.status_code == 200, posted.text
    assert (await poster.reverse(own["id"])).status_code == 403
    reverser = await member("view", "configure")
    assert (await reverser.reverse(own["id"])).status_code == 201


async def test_journals_need_the_whole_company(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, api: Api,
) -> None:  # fmt: skip
    draft = await api.draft()
    actions = ("view", "create", "edit", "delete", "approve", "configure")
    codes = [f"accounting.journal.{a}" for a in actions]

    async def member(scope: ScopeSpec) -> Api:
        headers = await _member(app, client, admin_engine, world, codes, [scope])
        return Api(client, headers, api.books)

    branch = await _branch(factory, world, world.company_x, "JB")
    local = await member(ScopeSpec(company_id=world.company_x, branch_id=branch))
    assert (await local.client.get(URL, headers=local.headers)).json()["items"] == []
    for denied in (
        await local.get(draft["id"]),
        await local.create(),
        await local.patch(draft, memo="x"),
        await local.delete(draft),
        await local.post(draft),
        await local.reverse(draft["id"]),
    ):
        assert _code(denied) == (403, "scope.denied")
    outside = await member(ScopeSpec(company_id=world.company_y))
    assert (await outside.client.get(URL, headers=outside.headers)).json()["items"] == []
    for hidden in (
        await outside.get(draft["id"]),
        await outside.create(),
        await outside.post(draft),
        await outside.reverse(draft["id"]),
    ):
        assert hidden.status_code == 404


async def test_the_account_mapping_is_read_set_and_audited(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, api: Api
) -> None:
    company = str(api.books.company)
    url = f"{API}/account-roles"

    async def read(headers: dict[str, str]) -> httpx.Response:
        return await client.get(url, headers=headers, params={"company_id": company})

    async def put(headers: dict[str, str], role: str, code: str) -> httpx.Response:
        body = {"company_id": company, "account_id": str(api.books.accounts[code])}
        return await client.put(f"{url}/{role}", headers=headers, json=body)

    empty = (await read(api.headers)).json()["items"]
    assert {x["account_id"] for x in empty} == {None}
    changed = await put(api.headers, "sales", "4100")
    assert changed.status_code == 200, changed.text
    (sales,) = [x for x in changed.json()["items"] if x["role"] == "sales"]
    assert (sales["account_label"][:4], sales["account_types"]) == ("4100", ["revenue"])
    wrong = await put(api.headers, "sales", "1110")
    assert _marked(wrong) == _invalid("account_id", "accounting.role_account_type")
    unknown = await put(api.headers, "nothing", "4100")
    assert _marked(unknown) == _invalid("role", "accounting.role_unknown")

    viewer = await _member(
        app, client, admin_engine, world, ["accounting.account_role.view"],
        [ScopeSpec(company_id=world.company_x)],
    )  # fmt: skip
    assert (await read(viewer)).status_code == 200
    assert (await put(viewer, "sales", "4100")).status_code == 403
    sql = (
        "SELECT count(*) AS n FROM audit_log "
        "WHERE tenant_id = :t AND entity_type = 'accounting_account_roles'"
    )
    assert (await api.books.sql(sql, t=world.tenant_id))[0].n == 1


async def test_the_model_metadata_describes_the_lines(api: Api) -> None:
    r = await api.client.get("/api/v1/meta/models/accounting.journal", headers=api.headers)
    assert r.status_code == 200, r.text
    lines = r.json()["lines"]
    assert (lines["balanced"], lines["totals"], lines["min"]) == (True, ["debit", "credit"], 2)
    assert [f["key"] for f in lines["fields"]] == ["account_id", "debit", "credit", "description"]


async def test_two_posts_at_once_post_once(api: Api) -> None:
    draft = await api.draft()
    results = await asyncio.gather(api.post(draft), api.post(draft))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert (await api.get(draft["id"])).json()["number"] == "JU/2026/12/0001"


def _post(journal: dict[str, Any]) -> Any:
    async def step(s: AsyncSession) -> None:
        await ManualJournalService(s).post(UUID(journal["id"]), expected_version=journal["version"])

    return step


async def test_the_second_post_and_edits_wait_for_posting(api: Api) -> None:
    draft = await api.draft()
    assert isinstance(await _race(api.books, _post(draft), _post(draft)), VersionConflict)

    other = await api.draft()

    async def edit(s: AsyncSession) -> None:
        data = JournalUpdate(memo="Terlambat")
        await ManualJournalService(s).update(UUID(other["id"]), data, expected_version=1)

    assert isinstance(await _race(api.books, _post(other), edit), VersionConflict)

    third = await api.draft()

    async def edit_first(s: AsyncSession) -> None:
        data = JournalUpdate(memo="Lebih dulu")
        await ManualJournalService(s).update(UUID(third["id"]), data, expected_version=1)

    assert isinstance(await _race(api.books, edit_first, _post(third)), VersionConflict)


async def test_posting_and_closing_a_period_do_not_cross(api: Api) -> None:
    books = api.books
    day = date(2026, 11, 20)
    draft = await api.draft(entry_date=str(day))

    async def close(s: AsyncSession) -> None:
        now = datetime(2026, 12, 15, tzinfo=UTC)
        await PeriodService(s).close(books.company, date(2026, 11, 30), expected=None, now=now)

    assert isinstance(await _race(books, close, _post(draft)), PeriodLocked)
    assert (await api.get(draft["id"])).json()["status"] == "draft"


async def test_a_posted_draft_cannot_be_edited_by_the_service(api: Api) -> None:
    draft = await api.draft()
    assert (await api.post(draft)).status_code == 200
    async with api.books.tx() as s:
        with pytest.raises(RecordPostedLocked):
            await ManualJournalService(s).update(
                UUID(draft["id"]), JournalUpdate(memo="x"), expected_version=2
            )
