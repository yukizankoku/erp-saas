# ruff: noqa: F811
"""Ekspor daftar org ke xlsx/csv (CORE-IMX-01/02): isi = isi daftar, izin, field kustom, audit."""

import asyncio
import csv
import io
import json
import threading
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.tenancy.context import tenant_context
from app.framework import list_export
from app.framework.errors import ExportBusy
from app.framework.ui_meta import exposed_fields, ui_models
from app.modules.iam.services import ScopeSpec
from app.modules.org.exports import FIELD_LABELS
from tests.integration.iam_helpers import World
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables, define, write_company  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import (  # noqa: F401
    API,
    VIEW,
    _branch,
    _code,
    _member,
    _owner,
    factory,
)

EXPORT = [*VIEW, "org.company.export", "org.branch.export", "org.warehouse.export"]
ROOT = Path(__file__).resolve().parents[3]


def _csv(r: httpx.Response) -> list[list[str]]:
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert r.content.startswith("\ufeff".encode())
    return list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))


@pytest.mark.parametrize("lang", ["id", "en"])
def test_labels_match_the_web_catalog(lang: str) -> None:
    raw = (ROOT / f"packages/i18n/src/locales/{lang}.json").read_text("utf-8")
    catalog = json.loads(raw)
    for key, labels in FIELD_LABELS.items():
        assert set(labels) == set(exposed_fields(*ui_models()[key]))
        for field, pair in labels.items():
            assert pair[lang == "en"] == catalog[f"field.{key}.{field}"]


async def test_csv_follows_filters_columns_sort_and_language(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await _branch(factory, world, world.company_x, "ZZ-2")
    await _branch(factory, world, world.company_x, "ZZ-1")
    await _branch(factory, world, world.company_y, "ZZ-3")
    member = await _member(app, client, admin_engine, world, EXPORT)
    params = {
        "format": "csv",
        "columns": "name,company_id,code",
        "q": "ZZ-",
        "sort": "-code",
        "filter[company_id][eq]": str(world.company_x),
        "page": "3",  # halaman daftar diabaikan: ekspor memuat semua baris
        "page_size": "1",
    }
    r = await client.get(f"{API}/branches/export", params=params, headers=member)
    company = await client.get(f"{API}/companies/{world.company_x}", headers=member)
    name = company.json()["legal_name"]
    assert _csv(r) == [
        ["Nama", "Perusahaan", "Kode"],
        ["Cabang ZZ-2", name, "ZZ-2"],
        ["Cabang ZZ-1", name, "ZZ-1"],
    ]
    disposition = r.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="org-branch-') and ".csv" in disposition
    assert r.headers["cache-control"] == "no-store"
    english = await client.get(
        f"{API}/branches/export",
        params={"format": "csv"},
        headers=member | {"Accept-Language": "en"},
    )
    assert _csv(english)[0] == ["Company", "Code", "Name"]  # urutan kolom di layar


async def test_xlsx_is_the_default_and_formulas_stay_text(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await define(factory, world.tenant_id, "note")
    await define(factory, world.tenant_id, "score", "decimal", config={"scale": 2})
    await write_company(
        factory, world.tenant_id, world.company_x, {"note": "=1+1", "score": "-2.50"}
    )
    member = await _member(app, client, admin_engine, world, EXPORT)
    r = await client.get(
        f"{API}/companies/export",
        params={"columns": "code,cf.note,cf.score,created_at"},
        headers=member,
    )
    assert r.status_code == 200, r.text
    sheet = load_workbook(io.BytesIO(r.content)).active
    rows = list(sheet.iter_rows())
    assert [c.value for c in rows[0]] == ["Kode", "NOTE", "SCORE", "Dibuat"]
    noted = next(row for row in rows[1:] if row[1].value)
    assert (noted[1].value, noted[1].data_type) == ("'=1+1", "s")
    assert noted[2].value == -2.5
    assert str(noted[3].value).endswith("+00:00")


async def test_columns_the_caller_cannot_read_are_refused_alike(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await define(factory, world.tenant_id, "secret", visible_role_ids=[])
    await write_company(factory, world.tenant_id, world.company_x, {"secret": "rahasia"})
    member = await _member(app, client, admin_engine, world, EXPORT)
    url = f"{API}/companies/export"
    bodies = []
    # Terlihat Owner saja, tak ada, disembunyikan di metadata, dan kolom sistem: jawaban identik.
    for column in ("cf.secret", "cf.nothing", "logo_key", "tenant_id"):
        r = await client.get(url, params={"format": "csv", "columns": column}, headers=member)
        assert _code(r) == (422, "list.field_not_allowed")
        bodies.append(r.json())
    assert all(b == bodies[0] for b in bodies)
    for bad in ("code,code", "code,", "Code", "code;name", "cf.", ",".join(["code"] * 200)):
        r = await client.get(url, params={"columns": bad}, headers=member)
        assert _code(r) == (422, "request.invalid"), bad
    assert (await client.get(url, params={"format": "pdf"}, headers=member)).status_code == 422
    owner = await _owner(app, client, admin_engine, world)
    r = await client.get(url, params={"format": "csv", "columns": "cf.secret"}, headers=owner)
    assert ["rahasia"] in _csv(r)


@pytest.mark.parametrize("path", ["companies", "branches", "warehouses"])
async def test_every_exportable_field_of_the_metadata_is_accepted(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, path: str
) -> None:
    """Web mengirim kolom dari metadata: yang tidak bisa diekspor harus ditandai di sana."""
    member = await _member(app, client, admin_engine, world, EXPORT)
    key = {"companies": "org.company", "branches": "org.branch", "warehouses": "org.warehouse"}
    meta = (await client.get(f"/api/v1/meta/models/{key[path]}", headers=member)).json()
    allowed = [f["key"] for f in meta["fields"] if f.get("exportable", True)]
    refused = [f["key"] for f in meta["fields"] if not f.get("exportable", True)]
    assert refused == (["npwp"] if path == "companies" else [])
    url = f"{API}/{path}/export"
    r = await client.get(
        url, params={"format": "csv", "columns": ",".join(allowed)}, headers=member
    )
    assert len(_csv(r)[0]) == len(allowed)
    for column in refused:
        r = await client.get(url, params={"columns": column}, headers=member)
        assert _code(r) == (422, "list.field_not_allowed")


async def test_needs_export_and_view_and_respects_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await _branch(factory, world, world.company_x, "SC-X")
    await _branch(factory, world, world.company_y, "SC-Y")
    url, params = f"{API}/branches/export", {"format": "csv", "q": "SC-"}
    for perms in (["org.branch.view"], ["org.branch.export"]):
        h = await _member(app, client, admin_engine, world, perms)
        r = await client.get(url, params=params, headers=h)
        assert _code(r) == (403, "permission.denied")
    h = await _member(app, client, admin_engine, world, EXPORT, scopes=[ScopeSpec(world.company_x)])
    assert [row[1] for row in _csv(await client.get(url, params=params, headers=h))] == [
        "Kode",
        "SC-X",
    ]


async def test_parent_filters_of_the_list_apply(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await _branch(factory, world, world.company_x, "PF-X")
    await _branch(factory, world, world.company_y, "PF-Y")
    member = await _member(app, client, admin_engine, world, EXPORT)
    params = {"format": "csv", "q": "PF-", "columns": "code"}
    for company, code in ((world.company_x, "PF-X"), (world.company_y, "PF-Y")):
        r = await client.get(
            f"{API}/branches/export", params=params | {"company_id": str(company)}, headers=member
        )
        assert _csv(r) == [["Kode"], [code]]
    r = await client.get(
        f"{API}/warehouses/export",
        params={"format": "csv", "branch_id": str(world.company_x)},  # bukan cabang → kosong
        headers=member,
    )
    assert len(_csv(r)) == 1


async def test_control_characters_do_not_break_the_file(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    perms = [*EXPORT, "org.branch.create"]
    member = await _member(app, client, admin_engine, world, perms)
    body = {"company_id": str(world.company_x), "code": "CTRL", "name": "a\x01=b;=1+1"}
    assert (await client.post(f"{API}/branches", json=body, headers=member)).status_code == 201
    params = {"q": "CTRL", "columns": "name"}
    r = await client.get(f"{API}/branches/export", params=params, headers=member)
    assert r.status_code == 200, r.text
    assert load_workbook(io.BytesIO(r.content)).active["A2"].value == "a=b;=1+1"
    r = await client.get(
        f"{API}/branches/export", params=params | {"format": "csv"}, headers=member
    )
    assert _csv(r)[1] == ["a=b;'=1+1"]


async def test_too_many_rows_is_refused_not_truncated(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for code in ("LM-1", "LM-2"):
        await _branch(factory, world, world.company_x, code)
    member = await _member(app, client, admin_engine, world, EXPORT)
    monkeypatch.setattr(list_export, "MAX_EXPORT_ROWS", 1)
    url, h = f"{API}/branches/export", member
    r = await client.get(url, params={"q": "LM-", "format": "csv"}, headers=h)
    assert _code(r) == (422, "export.too_many_rows")
    r = await client.get(url, params={"q": "LM-1", "format": "csv"}, headers=h)
    assert len(_csv(r)) == 2


async def test_every_export_is_audited_without_filter_values(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await _branch(factory, world, world.company_x, "AU-1")
    member = await _member(app, client, admin_engine, world, EXPORT)
    params = {"format": "csv", "q": "AU-1", "filter[company_id][eq]": str(world.company_x)}
    active = member | {"X-Company-Id": str(world.company_x)}
    r = await client.get(f"{API}/branches/export", params=params, headers=active)
    assert len(_csv(r)) == 2
    foreign = {"format": "csv", "company_id": str(uuid4())}
    r = await client.get(f"{API}/branches/export", params=foreign, headers=member)
    assert len(_csv(r)) == 1
    async with admin_engine.connect() as conn:
        sql = text(
            "SELECT entity_type, details, actor_user_id, company_id FROM audit_log "
            "WHERE tenant_id = :t AND action = 'export'"
        )
        rows = (await conn.execute(sql, {"t": world.tenant_id})).all()
    row, empty = sorted(rows, key=lambda r: -r.details["rows"])
    assert empty.company_id is None  # id dari query yang tidak cocok baris mana pun tak dicatat
    assert row.entity_type == "branches" and row.actor_user_id is not None
    assert row.company_id == world.company_x
    assert row.details == {
        "format": "csv",
        "rows": 1,
        "columns": ["company_id", "code", "name"],
        "filters": ["company_id"],
        "search": True,
    }


async def test_many_columns_lower_the_row_limit(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for code in ("CL-1", "CL-2"):
        await _branch(factory, world, world.company_x, code)
    member = await _member(app, client, admin_engine, world, EXPORT)
    monkeypatch.setattr(list_export, "MAX_EXPORT_CELLS", 3)
    url, params = f"{API}/branches/export", {"q": "CL-", "format": "csv"}
    r = await client.get(url, params=params | {"columns": "code,name"}, headers=member)
    assert _code(r) == (422, "export.too_many_rows")
    r = await client.get(url, params=params | {"columns": "code"}, headers=member)
    assert len(_csv(r)) == 3


async def test_rate_limit_counts_finished_exports_per_user(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = await _member(app, client, admin_engine, world, EXPORT)
    second = await _member(app, client, admin_engine, world, EXPORT)
    monkeypatch.setattr(list_export, "EXPORTS_PER_MINUTE", 2)
    params = {"format": "csv"}
    for path in ("companies", "branches"):  # semua daftar berbagi jatah
        _csv(await client.get(f"{API}/{path}/export", params=params, headers=first))
    r = await client.get(f"{API}/warehouses/export", params=params, headers=first)
    assert _code(r) == (429, "export.rate_limited")
    assert r.headers["retry-after"] == "60"
    _csv(await client.get(f"{API}/warehouses/export", params=params, headers=second))


async def test_refused_exports_count_towards_the_rate_limit(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = await _member(app, client, admin_engine, world, EXPORT)
    monkeypatch.setattr(list_export, "EXPORTS_PER_MINUTE", 2)
    url, params = f"{API}/companies/export", {"format": "csv", "columns": "npwp"}
    for _ in range(2):
        assert _code(await client.get(url, params=params, headers=member))[0] == 422
    r = await client.get(url, params=params, headers=member)
    assert _code(r) == (429, "export.rate_limited")
    monkeypatch.setattr(list_export, "_WINDOW_SECONDS", 0.0)  # jendela lewat → bersih lagi
    assert _code(await client.get(url, params=params, headers=member))[0] == 422
    assert len(list_export._attempts) == 1


async def test_slots_are_shared_fairly_between_tenants_and_users() -> None:
    session = cast(AsyncSession, None)  # tanpa pengguna/DB tidak dipakai sebelum slot diambil
    a, b, ann = uuid4(), uuid4(), uuid4()
    list_export._running.update({(a, uuid4()), (a, ann)})
    try:
        with tenant_context(a), pytest.raises(ExportBusy):  # jatah tenant A habis
            async with list_export.export_slot(session):
                pass
        with tenant_context(b, user_id=ann), pytest.raises(ExportBusy):  # akun yang sama
            async with list_export.export_slot(session):
                pass
        with tenant_context(b):  # slot terakhir tersisa untuk tenant lain
            async with list_export.export_slot(session):
                assert len(list_export._running) == 3
    finally:
        list_export._running.clear()
        list_export._attempts.clear()


async def test_a_cancelled_request_keeps_its_slot_until_the_file_is_written(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = await _member(app, client, admin_engine, world, EXPORT)
    writing, release = threading.Event(), threading.Event()

    def slow(*_: Any, **__: Any) -> bytes:
        writing.set()
        assert release.wait(20)
        return b""

    monkeypatch.setattr(list_export, "write_rows_csv", slow)
    task = asyncio.create_task(
        client.get(f"{API}/branches/export", params={"format": "csv"}, headers=member)
    )
    try:
        assert await asyncio.to_thread(writing.wait, 10)
        task.cancel()
        await asyncio.sleep(0.05)
        assert len(list_export._running) == 1
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list_export._running == set()


async def _open_transactions(admin_engine: AsyncEngine) -> set[int]:
    async with admin_engine.connect() as conn:
        pids = await conn.scalars(
            text(
                "SELECT pid FROM pg_stat_activity WHERE datname = current_database() "
                "AND state LIKE 'idle in transaction%'"
            )
        )
        return set(pids)


async def test_slots_are_limited_and_the_connection_is_free_while_writing(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second, third = [
        await _member(app, client, admin_engine, world, EXPORT) for _ in range(3)
    ]
    monkeypatch.setattr(list_export, "MAX_CONCURRENT_EXPORTS", 2)
    writing, release = threading.Semaphore(0), threading.Event()
    before = await _open_transactions(admin_engine)  # sisa test lain di database yang sama
    original = list_export.write_rows_csv

    def slow(*args: Any, **kwargs: Any) -> bytes:
        writing.release()
        assert release.wait(20)
        return original(*args, **kwargs)

    monkeypatch.setattr(list_export, "write_rows_csv", slow)
    url, params = f"{API}/branches/export", {"format": "csv"}

    def start(headers: dict[str, str]) -> asyncio.Task[httpx.Response]:
        return asyncio.create_task(client.get(url, params=params, headers=headers))

    try:
        one = start(first)
        assert await asyncio.to_thread(writing.acquire, timeout=10)
        same_user = await client.get(url, params=params, headers=first)
        assert _code(same_user) == (429, "export.busy")
        assert same_user.headers["retry-after"] == "10"
        two = start(second)
        assert await asyncio.to_thread(writing.acquire, timeout=10)
        assert _code(await client.get(url, params=params, headers=third)) == (429, "export.busy")
        # Dua berkas sedang ditulis, tak satu pun menahan transaksi.
        assert await _open_transactions(admin_engine) - before == set()
    finally:
        release.set()
    assert len(_csv(await one)) >= 1 and len(_csv(await two)) >= 1
    assert list_export._running == set()
    assert (await client.get(url, params=params, headers=third)).status_code == 200


async def test_a_failed_export_gives_its_slot_back(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = await _member(app, client, admin_engine, world, EXPORT)
    monkeypatch.setattr(list_export, "MAX_EXPORT_ROWS", 1)
    url = f"{API}/companies/export"
    for _ in range(2):
        r = await client.get(url, params={"format": "csv"}, headers=member)
        assert _code(r) == (422, "export.too_many_rows")
    assert list_export._running == set()
