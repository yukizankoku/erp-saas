# ruff: noqa: F811
"""Impor daftar org dari xlsx/csv (CORE-IMX-03..06): simulasi, simpan, izin, scope, kuota, audit."""

import asyncio
import csv
import io
import json
import zipfile
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.framework import list_export, list_import
from app.framework.errors import _MESSAGES
from app.framework.list_import import _PYDANTIC_CODES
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
from tests.integration.test_plan_quota import set_plan

MENUS = ("company", "branch", "warehouse")
IMPORT = [*VIEW, *(f"org.{m}.{a}" for m in MENUS for a in ("import", "create", "edit"))]
Rows = list[list[Any]]


def _csv(rows: Rows) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue().encode()


def _xlsx(rows: Rows) -> bytes:
    wb = Workbook()
    for row in rows:
        wb.active.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


async def _post(
    client: httpx.AsyncClient,
    path: str,
    headers: dict[str, str],
    data: Rows | bytes,
    **params: Any,
) -> httpx.Response:
    content = data if isinstance(data, bytes) else _csv(data)
    return await client.post(
        f"{API}/{path}/import",
        content=content,
        params=params,
        headers={"Content-Type": "application/octet-stream"} | headers,
    )


def _report(r: httpx.Response) -> dict[str, Any]:
    assert r.status_code == 200, r.text
    return dict(r.json())


def _found(report: dict[str, Any]) -> list[tuple[int, str | None, str]]:
    return [(i["row"], i["column"], i["code"]) for i in report["issues"]]


async def _codes(admin: AsyncEngine, world: World, table: str = "branches") -> dict[str, Any]:
    async with admin.connect() as conn:
        rows = await conn.execute(
            text(f"SELECT code, * FROM {table} WHERE tenant_id = :t"),  # noqa: S608
            {"t": world.tenant_id},
        )
        return {r._mapping["code"]: dict(r._mapping) for r in rows}


async def _company_code(admin: AsyncEngine, company: Any) -> str:
    async with admin.connect() as conn:
        found = await conn.scalar(text("SELECT code FROM companies WHERE id = :i"), {"i": company})
        return str(found)


async def test_dry_run_reports_the_same_result_as_the_real_run_and_saves_nothing(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    await _branch(factory, world, world.company_x, "OLD")
    company = await _company_code(admin_engine, world.company_x)
    before = await _codes(admin_engine, world)
    rows: Rows = [
        ["Perusahaan", "Kode", "Nama", "Catatan"],
        [company, "NEW", "Cabang Baru", "abaikan"],
        [company, "OLD", "Nama Diubah", None],
    ]
    for data in (rows, _xlsx(rows)):
        dry = _report(await _post(client, "branches", member, data))
        assert (dry["dry_run"], dry["applied"], dry["stopped"]) == (True, False, None)
        assert (dry["total"], dry["created"], dry["updated"], dry["failed"]) == (2, 1, 1, 0)
        assert dry["header"] == rows[0] and dry["missing"] == []
        assert {c["key"]: c["index"] for c in dry["columns"]} == {
            "company_id": 0,
            "code": 1,
            "name": 2,
            "timezone": None,
            "address": None,
        }
        assert dry["sample"] == [[*rows[1]], [*rows[2]]]
        assert await _codes(admin_engine, world) == before
    done = _report(await _post(client, "branches", member, rows, dry_run="false"))
    assert (done["applied"], done["created"], done["updated"]) == (True, 1, 1)
    after = await _codes(admin_engine, world)
    assert set(after) == {*before, "NEW"}
    assert after["OLD"]["name"] == "Nama Diubah"
    assert after["OLD"]["version"] == before["OLD"]["version"] + 1
    # Impor ulang berkas yang sama memperbarui, tidak menggandakan.
    again = _report(await _post(client, "branches", member, rows, dry_run="false"))
    assert (again["created"], again["updated"]) == (0, 2)


async def test_audit_marks_rows_as_import_and_records_one_event(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    rows: Rows = [["code", "legal_name"], ["AUD1", "PT Satu"], ["AUD2", None]]
    await _post(client, "companies", member, rows, mode="skip_errors")
    _report(await _post(client, "companies", member, rows, dry_run="false", mode="skip_errors"))
    async with admin_engine.connect() as conn:
        found = (
            await conn.execute(
                text(
                    "SELECT to_jsonb(a) AS row FROM audit_log a WHERE tenant_id = :t "
                    "AND (source = 'import' OR action = 'import') ORDER BY id"
                ),
                {"t": world.tenant_id},
            )
        ).scalars()
        events = list(found)
    assert sorted(e["action"] for e in events) == ["create", "import"]
    summary = json.dumps(next(e for e in events if e["action"] == "import"))
    assert '"created": 1' in summary and '"failed": 1' in summary
    assert "PT Satu" not in summary  # tanpa nilai


async def test_all_or_nothing_and_skip_errors(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    company = await _company_code(admin_engine, world.company_x)
    rows: Rows = [
        ["company_id", "code", "name", "timezone"],
        [company, "OK1", "Baik", "Asia/Jakarta"],
        [company, None, "Tanpa kode", None],
        ["TIDAK-ADA", "BAD2", "Perusahaan salah", None],
        [company, "BAD3", None, None],
        [company, "OK1", "Ganda", None],
        [company, "BAD4", "Zona salah", "Mars/Olympus"],
        [company, "x" * 200, "Kode panjang", None],
    ]
    expected = [
        (3, "code", "required"),
        (4, "company_id", "not_found"),
        (5, "name", "required"),
        (6, "code", "duplicate"),
        (7, "timezone", "invalid"),
        (8, "code", "max_length"),
    ]
    blocked = _report(await _post(client, "branches", member, rows, dry_run="false"))
    assert (blocked["applied"], blocked["created"], blocked["failed"]) == (False, 1, 6)
    assert _found(blocked) == expected
    assert "OK1" not in await _codes(admin_engine, world)
    done = _report(
        await _post(client, "branches", member, rows, dry_run="false", mode="skip_errors")
    )
    assert done["applied"] and _found(done) == expected
    codes = await _codes(admin_engine, world)
    assert codes["OK1"]["name"] == "Baik" and not {"BAD2", "BAD3", "BAD4"} & set(codes)


async def test_messages_and_error_file_follow_the_language(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    rows: Rows = [["Kode", "Nama badan hukum"], ["E1", None], ["E2", None], ["E3", None]]
    monkeypatch.setattr(list_import, "MAX_ISSUES", 1)
    for lang, message in (("id", "Field ini wajib diisi."), ("en", "This field is required.")):
        headers = member | {"Accept-Language": lang}
        report = _report(await _post(client, "companies", headers, rows))
        assert [i["msg"] for i in report["issues"]] == [message] and report["issues_truncated"]
        r = await _post(client, "companies", headers, rows, result="error_file")
        assert r.headers["cache-control"] == "no-store" and "errors-" in str(r.headers)
        sheet = load_workbook(io.BytesIO(r.content)).active
        found = [[c.value for c in row] for row in sheet.iter_rows()]
        assert len(found) == 4 and found[1][0] == 2 and found[1][2] == message
    r = await _post(client, "companies", member, rows, result="error_file", dry_run="false")
    assert _code(r) == (422, "request.invalid")


async def test_every_issue_code_has_a_message() -> None:
    codes = {"duplicate", "not_found", "ambiguous", "invalid", "required", "type", "choice"}
    codes |= {"formula"}
    for code in codes | set(_PYDANTIC_CODES.values()):
        for lang in ("id", "en"):
            assert list_import._message(code, lang)
    assert set(_MESSAGES["import.busy"]) == {"id", "en"}


async def test_template_can_be_filled_in_and_imported(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await define(factory, world.tenant_id, "secret", editable_role_ids=[])
    await define(factory, world.tenant_id, "score", "decimal", config={"scale": 2})
    member = await _member(app, client, admin_engine, world, IMPORT)
    for lang in ("id", "en"):
        headers = member | {"Accept-Language": lang}
        r = await client.get(f"{API}/companies/import/template", headers=headers)
        assert r.status_code == 200 and "org-company-template" in str(r.headers)
        wb = load_workbook(io.BytesIO(r.content))
        keys = [c.value for c in next(iter(wb["_meta"].iter_rows(min_row=2, max_row=2)))]
        names = str([c.value for row in wb["_meta"].iter_rows() for c in row])
        assert keys and "cf.score" in names and "cf.secret" not in names
        assert "logo_key" not in names
        out = io.BytesIO()
        wb.save(out)
        report = _report(await _post(client, "companies", member, out.getvalue()))
        assert (report["created"], report["failed"]) == (1, 0), report["issues"]


async def test_custom_fields_are_converted_validated_and_kept_when_blank(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    tenant = world.tenant_id
    options = [{"value": v, "label": {"id": v}} for v in ("a", "b")]
    await define(factory, tenant, "note")
    await define(factory, tenant, "qty", "integer")
    await define(factory, tenant, "score", "decimal", config={"scale": 2})
    await define(factory, tenant, "since", "date")
    await define(factory, tenant, "vip", "boolean")
    await define(factory, tenant, "tags", "multi_choice", config={"options": options})
    await define(factory, tenant, "fee", "money", config={})
    await define(factory, tenant, "locked", editable_role_ids=[])
    member = await _member(app, client, admin_engine, world, IMPORT)
    header = ["code", "legal_name", "NOTE", "qty", "SCORE", "Since", "vip", "tags", "fee", "locked"]
    good = ["CF1", "PT CF", "halo", 3, "1.5", "25/12/2026", "Ya", "a, b", "IDR 100.50", "x"]
    bad = ["CF2", "PT CF", "halo", "tiga", "1.555", "kapan", "Ya", "a, z", "100 200", None]
    url = {"dry_run": "false", "mode": "skip_errors"}
    report = _report(await _post(client, "companies", member, [header, good, bad], **url))
    # Kolom yang tak boleh diubah pemanggil tidak dikenal: tidak dipetakan, tidak ditulis.
    assert "cf.locked" not in {c["key"] for c in report["columns"]}
    assert (report["created"], report["failed"]) == (1, 1), report["issues"]
    assert _found(report) == [(3, "cf.qty", "type"), (3, "cf.since", "type")]
    stored = (await _codes(admin_engine, world, "companies"))["CF1"]["custom_fields"]
    assert stored["note"] == "halo" and stored["qty"] == 3 and stored["score"] == "1.50"
    assert stored["since"] == "2026-12-25" and stored["vip"] is True
    assert stored["tags"] == ["a", "b"] and stored["fee"]["currency"] == "IDR"
    assert "locked" not in stored
    bad[3], bad[5] = 1, None
    report = _report(await _post(client, "companies", member, [header, bad]))
    assert {c for _, c, _ in _found(report)} == {"cf.score", "cf.tags", "cf.fee"}
    blank = [["code", "NOTE", "qty"], ["CF1", None, 4]]
    _report(await _post(client, "companies", member, blank, dry_run="false"))
    kept = (await _codes(admin_engine, world, "companies"))["CF1"]
    assert kept["custom_fields"]["note"] == "halo" and kept["custom_fields"]["qty"] == 4
    assert kept["legal_name"] == "PT CF"


async def test_explicit_mapping_wins_and_rejects_unknown_columns_alike(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await define(factory, world.tenant_id, "locked", editable_role_ids=[])
    member = await _member(app, client, admin_engine, world, IMPORT)
    rows: Rows = [["A", "B", "Kode"], ["MAP1", "PT Peta", "lain"]]
    report = _report(await _post(client, "companies", member, rows, map=["0:code", "1:legal_name"]))
    assert report["created"] == 1
    unmapped = _report(await _post(client, "companies", member, rows, map=["1:legal_name"]))
    assert unmapped["missing"] == ["code"] and unmapped["issues"] == []
    assert (unmapped["total"], unmapped["created"]) == (1, 0)
    bodies = []
    for key in ("cf.locked", "cf.nothing", "logo_key", "tenant_id", "npwp2"):
        r = await _post(client, "companies", member, rows, map=[f"0:{key}"])
        assert _code(r) == (422, "request.invalid"), key
        bodies.append(r.json())
    assert all(b == bodies[0] for b in bodies)
    for bad in (["9:code"], ["x:code"], ["0:code", "0:legal_name"], ["0:code", "1:code"], ["0"]):
        r = await _post(client, "companies", member, rows, map=bad)
        assert _code(r) == (422, "request.invalid"), bad


async def test_permissions_are_checked_per_action(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await _branch(factory, world, world.company_x, "HAVE")
    company = await _company_code(admin_engine, world.company_x)
    rows: Rows = [["company_id", "code", "name"], [company, "HAVE", "Ubah"], [company, "NEW", "B"]]
    allowed = {
        ("org.branch.view", "org.branch.import", "org.company.view", "org.branch.create"): [2],
        ("org.branch.view", "org.branch.import", "org.company.view", "org.branch.edit"): [3],
        ("org.branch.view", "org.branch.import", "org.company.view"): [2, 3],
    }
    for perms, refused in allowed.items():
        member = await _member(app, client, admin_engine, world, list(perms))
        report = _report(await _post(client, "branches", member, rows))
        assert [(r, c) for r, _, c in _found(report)] == [(r, "permission.denied") for r in refused]
    for perms in (
        ["org.branch.import", "org.branch.create"],
        [p for p in IMPORT if not p.endswith(".import")],
    ):
        member = await _member(app, client, admin_engine, world, perms)
        assert (await _post(client, "branches", member, rows)).status_code == 403


async def test_scope_and_active_company_limit_what_is_found_and_written(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await _branch(factory, world, world.company_y, "YOLD")
    x = await _company_code(admin_engine, world.company_x)
    y = await _company_code(admin_engine, world.company_y)
    only_x = await _member(
        app, client, admin_engine, world, IMPORT, [ScopeSpec(company_id=world.company_x)]
    )
    header = ["company_id", "code", "name"]
    rows: Rows = [header, [y, "YOLD", "Bajak"], [y, "YNEW", "Baru"], [x, "XNEW", "Baru"]]
    report = _report(await _post(client, "branches", only_x, rows))
    assert _found(report) == [(2, "company_id", "not_found"), (3, "company_id", "not_found")]
    assert report["created"] == 1
    # Company aktif: kolom perusahaan boleh kosong; menyebut company lain ditolak.
    everywhere = await _member(app, client, admin_engine, world, IMPORT)
    active = everywhere | {"X-Company-Id": str(world.company_x)}
    report = _report(await _post(client, "branches", active, [["code", "name"], ["AC1", "Aktif"]]))
    assert (report["created"], report["missing"]) == (1, [])
    report = _report(await _post(client, "branches", active, rows))
    assert _found(report)[0] == (2, "company_id", "not_found")
    # Admin cabang tidak bisa mengubah perusahaannya lewat impor.
    branch_admin = await _member(
        app, client, admin_engine, world, IMPORT,
        [ScopeSpec(company_id=world.company_x, branch_id=world.branch_a)],
    )  # fmt: skip
    report = _report(
        await _post(client, "companies", branch_admin, [["code", "legal_name"], [x, "PT Lain"]])
    )
    assert report["failed"] == 1 and report["updated"] == 0


async def test_branch_reference_must_belong_to_the_same_company(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    x = await _company_code(admin_engine, world.company_x)
    await _branch(factory, world, world.company_x, "BX")
    await _branch(factory, world, world.company_y, "BY")
    member = await _member(app, client, admin_engine, world, IMPORT)
    rows: Rows = [
        ["company_id", "branch_id", "code", "name"],
        [x, "BX", "W1", "Gudang"],
        [x, "Cabang BX", "W2", "Lewat nama"],
        [x, "BY", "W3", "Cabang company lain"],
    ]
    report = _report(await _post(client, "warehouses", member, rows, dry_run="false"))
    assert _found(report) == [(4, "branch_id", "not_found")] and not report["applied"]
    done = _report(await _post(client, "warehouses", member, rows[:3], dry_run="false"))
    assert done["applied"] and done["created"] == 2


async def test_plan_limits_apply_to_rows_and_records(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    company = await _company_code(admin_engine, world.company_x)
    have = len(await _codes(admin_engine, world))
    header: list[Any] = ["company_id", "code", "name"]
    rows = [header, *([company, f"Q{i}", "Cabang"] for i in range(4))]
    await set_plan(admin_engine, world.tenant_id, "business", max_branches=have + 2)
    report = _report(await _post(client, "branches", member, rows, mode="skip_errors"))
    assert report["created"] == 2
    assert [(r, c) for r, _, c in _found(report)] == [
        (4, "plan.limit_exceeded"),
        (5, "plan.limit_exceeded"),
    ]
    await set_plan(admin_engine, world.tenant_id, "business", import_max_rows=3)
    r = await _post(client, "branches", member, rows)
    assert _code(r) == (422, "imx.too_many_rows") and r.json()["details"] == {"limit": 3}
    _report(await _post(client, "branches", member, rows[:4]))


async def test_dangerous_or_oversized_files_are_refused(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "0" * 20_000_000)
    for data, code in (
        (bomb.getvalue(), "imx.zip_bomb"),
        (b"%PDF-1.7 bukan tabel \x00\x01", "imx.unsupported_format"),
        (b"", "imx.invalid_file"),
    ):
        r = await _post(client, "companies", member, data)
        assert _code(r)[0] == 422 and r.json()["code"] in {code, "imx.invalid_file"}, r.text
    monkeypatch.setattr(list_import, "MAX_IMPORT_BYTES", 100)
    r = await _post(client, "companies", member, b"code\n" + b"A\n" * 200)
    assert _code(r) == (413, "imx.file_too_large")


async def test_imports_are_rate_limited_apart_from_exports(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = await _member(app, client, admin_engine, world, [*IMPORT, "org.company.export"])
    monkeypatch.setattr(list_import, "IMPORTS_PER_MINUTE", 2)
    rows: Rows = [["code", "legal_name"], ["R1", "PT R"]]
    for _ in range(2):
        _report(await _post(client, "companies", member, rows))
    r = await _post(client, "companies", member, rows)
    assert _code(r) == (429, "import.rate_limited") and r.headers["retry-after"] == "60"
    assert (await client.get(f"{API}/companies/export", headers=member)).status_code == 200
    assert list_export._running == set()


async def test_an_import_that_takes_too_long_saves_nothing(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    monkeypatch.setattr(list_import, "APPLY_SECONDS", -1.0)
    rows: Rows = [["code", "legal_name"], ["T1", "PT T"]]
    report = _report(
        await _post(client, "companies", member, rows, dry_run="false", mode="skip_errors")
    )
    assert (report["stopped"], report["applied"]) == ("time", False)
    assert "T1" not in await _codes(admin_engine, world, "companies")


async def test_a_slow_upload_gives_up_its_slot(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    monkeypatch.setattr(list_import, "UPLOAD_SECONDS", 0.05)

    async def body() -> AsyncIterator[bytes]:
        yield b"code,legal_name\n"
        await asyncio.sleep(5)
        yield b"S1,PT S\n"

    r = await client.post(f"{API}/companies/import", content=body(), headers=member)
    assert _code(r) == (408, "imx.upload_timeout")
    assert list_export._running == set()


async def test_a_locked_record_fails_the_import_instead_of_hanging(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    rows: Rows = [["code", "legal_name"], ["L1", "PT Lama"]]
    _report(await _post(client, "companies", member, rows, dry_run="false"))
    async with admin_engine.connect() as other:
        await other.execute(text("SELECT 1 FROM companies WHERE code = 'L1' FOR UPDATE"))
        async with asyncio.timeout(10):
            r = await _post(client, "companies", member, [rows[0], ["L1", "PT Baru"]])
        await other.rollback()
    assert _code(r) == (409, "record.version_conflict"), r.text
    assert list_export._running == set()


async def test_a_custom_label_cannot_take_over_a_system_column(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    # Label bahasa lain sama dengan kunci sistem, lalu dengan label sistem dalam bahasa itu.
    name = FIELD_LABELS["org.company"]["legal_name"][1]
    await define(factory, world.tenant_id, "old_code", label={"id": "Kode lama", "en": "CODE"})
    await define(factory, world.tenant_id, "old_name", label={"id": "Nama lama", "en": name})
    member = await _member(app, client, admin_engine, world, IMPORT)
    rows: Rows = [["code", name, "Kode lama", "Nama lama"], ["A1", "PT A", "x", "y"]]
    report = _report(await _post(client, "companies", member, rows))
    index = {c["key"]: c["index"] for c in report["columns"]}
    assert (index["code"], index["legal_name"]) == (0, 1)
    assert (index["cf.old_code"], index["cf.old_name"], report["created"]) == (2, 3, 1)


async def test_import_is_refused_while_the_plan_is_read_only(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    member = await _member(app, client, admin_engine, world, IMPORT)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tenant_plans SET status = 'read_only' WHERE tenant_id = :t"),
            {"t": world.tenant_id},
        )
    r = await _post(client, "companies", member, [["code", "legal_name"], ["RO", "PT RO"]])
    assert r.status_code in (402, 403, 409) and r.json()["code"].startswith("plan.")
