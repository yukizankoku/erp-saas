# ruff: noqa: F811
"""API HTTP `/api/v1/numbering/*` (PostgreSQL+RLS): izin, scope, error, pratinjau.

Isolasi lintas-tenant per rute diuji harness (`tests/isolation/specs.py`); di sini fungsional.
"""

from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.modules.iam.services import ScopeSpec
from app.modules.numbering import controllers
from app.modules.numbering.service import NumberingService
from app.modules.org.schemas import BranchCreate
from app.modules.org.services import BranchService
from tests.integration.iam_helpers import World, add_member, tenant_headers, tenant_session
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_numbering import scope, seq_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/numbering"
VIEW = "core.numbering.view"
CONF = "core.numbering.configure"


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None, seq_tables: None) -> Factory:
    return session_factory


async def _hdr(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World,
    perms: list[str] | None = None, *, scopes: list[ScopeSpec] | None = None, **extra: str,
) -> dict[str, str]:  # fmt: skip
    user_id, email, *_ = await add_member(
        admin, world.tenant_id, permissions=[VIEW, CONF] if perms is None else perms,
        scope_all=scopes is None, scopes=scopes,
    )  # fmt: skip
    return await tenant_headers(app, client, user_id, email, world.tenant_id, **extra)


def _body(company_id: UUID, **kw: Any) -> dict[str, Any]:
    return {"company_id": str(company_id), "doc_type": f"t.d{uuid7().hex[-12:]}",
            "pattern": "INV/{SEQ:4}", **kw}  # fmt: skip


async def _create(
    client: httpx.AsyncClient, headers: dict[str, str], company_id: UUID, **kw: Any
) -> dict[str, Any]:
    res = await client.post(f"{API}/series", json=_body(company_id, **kw), headers=headers)
    assert res.status_code == 201, res.text
    return dict(res.json())


def _err(res: httpx.Response) -> tuple[int, str]:
    assert res.headers["content-type"] == "application/problem+json", res.text
    return res.status_code, res.json()["code"]


async def _counters(admin: AsyncEngine, tenant_id: UUID) -> list[tuple[Any, ...]]:
    sql = (
        "SELECT series_id, period_key, next_value, version FROM number_series_counters "
        "WHERE tenant_id = :t ORDER BY id"
    )
    async with admin.connect() as conn:
        return [tuple(r) for r in await conn.execute(text(sql), {"t": tenant_id})]


async def test_doc_types_follow_view_permission(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(controllers, "numbered_keys", lambda: ["org.branch", "org.warehouse"])
    seen = await _hdr(app, client, admin_engine, world, [VIEW, "org.branch.view"])
    assert (await client.get(f"{API}/doc-types", headers=seen)).json() == {"items": ["org.branch"]}
    none = await _hdr(app, client, admin_engine, world, ["org.branch.view"])
    assert (await client.get(f"{API}/doc-types", headers=none)).status_code == 403


async def test_permissions(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    assert (await client.get(f"{API}/series")).status_code == 401
    none = await _hdr(app, client, admin_engine, world, [])
    view = await _hdr(app, client, admin_engine, world, [VIEW])
    conf = await _hdr(app, client, admin_engine, world, [CONF])
    row = await _create(client, conf, world.company_x)
    preview = {"company_id": str(world.company_x), "pattern": "{SEQ}"}
    assert (await client.get(f"{API}/series", headers=none)).status_code == 403
    assert (await client.get(f"{API}/series", headers=conf)).status_code == 403
    assert (await client.get(f"{API}/series/{row['id']}", headers=view)).status_code == 200
    for method, url, body in (
        ("POST", "series", _body(world.company_x)),
        ("PATCH", f"series/{row['id']}", {"active": False}),
        ("POST", "preview", preview),
    ):
        res = await client.request(method, f"{API}/{url}", json=body, headers=view)
        assert _err(res) == (403, "permission.denied")


async def test_crud_filters_versioning(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    company = await _create(client, h, world.company_x)
    branch = await _create(client, h, world.company_x, branch_id=str(world.branch_a))
    other = await _create(client, h, world.company_y)

    async def ids(**params: Any) -> set[str]:
        res = await client.get(f"{API}/series", params=params, headers=h)
        assert res.status_code == 200, res.text
        return {s["id"] for s in res.json()["items"]}

    assert {company["id"], branch["id"], other["id"]} <= await ids()
    assert other["id"] not in await ids(company_id=str(world.company_x))
    assert await ids(branch_id=str(world.branch_a)) == {branch["id"]}
    assert await ids(doc_type=company["doc_type"]) == {company["id"]}
    page = (await client.get(f"{API}/series", params={"page_size": 1}, headers=h)).json()
    assert len(page["items"]) == 1 and page["has_more"] is True

    url = f"{API}/series/{company['id']}"
    assert (await client.get(url, headers=h)).headers["etag"] == '"1"'
    off = {"active": False}
    assert _err(await client.patch(url, json=off, headers=h)) == (
        428,
        "record.precondition_required",
    )
    res = await client.patch(url, json=off, headers={**h, "If-Match": "1"})
    assert res.status_code == 200 and res.headers["etag"] == '"2"'
    assert await ids(active="false", company_id=str(world.company_x)) == {company["id"]}
    stale = await client.patch(url, json={"active": True}, headers={**h, "If-Match": "1"})
    assert _err(stale) == (409, "record.version_conflict")
    bad = await client.patch(url, json={"pattern": "x"}, headers={**h, "If-Match": "2"})
    assert _err(bad) == (422, "numbering.invalid_pattern")


async def test_create_errors(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)

    async def post(body: dict[str, Any]) -> tuple[int, str]:
        return _err(await client.post(f"{API}/series", json=body, headers=h))

    row = await _create(client, h, world.company_x)
    duplicate = _body(world.company_x, doc_type=row["doc_type"])
    assert await post(duplicate) == (409, "numbering.series_exists")
    invalid = (422, "record.reference_invalid")
    assert await post(_body(uuid7())) == invalid
    assert await post(_body(world.company_x, branch_id=str(uuid7()))) == invalid
    assert await post(_body(world.company_y, branch_id=str(world.branch_a))) == invalid
    async with tenant_session(admin_engine, world.tenant_id) as session:
        branches = BranchService(session)
        gone = await branches.create(BranchCreate(company_id=world.company_x, code="Z", name="Z"))
        gone_id = gone.id
        await branches.soft_delete(gone_id, expected_version=gone.version)
        await session.commit()
    assert await post(_body(world.company_x, branch_id=str(gone_id))) == invalid
    for kw in ({"pattern": "no-seq"}, {"doc_type": "BAD"}, {"reset_period": "yearly"}):
        assert await post(_body(world.company_x, **kw)) == (422, "numbering.invalid_pattern")
    for kw in ({"device_id": "a\x00b"}, {"next_value": 1}):
        assert await post(_body(world.company_x, **kw)) == (422, "request.invalid")
    res = await client.post(f"{API}/series", json=duplicate, headers={**h, "Accept-Language": "en"})
    assert res.json()["title"] == "Series already exists"
    # {BRANCH} pada seri company sah (kode cabang diisi saat penerbitan), sama dengan service.
    await _create(client, h, world.company_x, pattern="{BRANCH}/{SEQ}")


async def test_reset_period_locked_after_issue(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    row = await _create(client, h, world.company_x, pattern="{YYYY}/{SEQ}")
    async with scope(factory, world.tenant_id) as s:
        await NumberingService(s).next_number(row["doc_type"], world.company_x)
    res = await client.patch(
        f"{API}/series/{row['id']}", json={"reset_period": "yearly"},
        headers={**h, "If-Match": "1"},
    )  # fmt: skip
    assert _err(res) == (409, "numbering.reset_period_locked")


async def test_preview_writes_nothing(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    row = await _create(client, h, world.company_x)
    async with scope(factory, world.tenant_id) as s:
        await NumberingService(s).next_number(row["doc_type"], world.company_x)
    before = await _counters(admin_engine, world.tenant_id)

    async def preview(pattern: str, **kw: Any) -> httpx.Response:
        body = {"company_id": str(world.company_x), "pattern": pattern, **kw}
        return await client.post(f"{API}/preview", json=body, headers=h)

    res = await preview("{COMPANY}/{BRANCH}/{SEQ:4}", branch_id=str(world.branch_a))
    assert res.json() == {"sample": "X/A/0001"}
    assert (await preview(row["pattern"])).json() == {"sample": "INV/0001"}
    assert _err(await preview("{BRANCH}/{SEQ}")) == (422, "numbering.context_invalid")
    assert _err(await preview("{SEQ}{SEQ}")) == (422, "numbering.invalid_pattern")
    assert _err(await preview("{SEQ}", reset_period="yearly")) == (422, "numbering.invalid_pattern")
    assert _err(await preview("{SEQ}", branch_id=str(uuid7()))) == (404, "record.not_found")
    assert _err(await preview("{SEQ}", company_id=str(uuid7()))) == (404, "record.not_found")
    wrong = await preview("{SEQ}", company_id=str(world.company_y), branch_id=str(world.branch_a))
    assert _err(wrong) == (422, "numbering.context_invalid")
    assert await _counters(admin_engine, world.tenant_id) == before
    async with scope(factory, world.tenant_id) as s:
        number = await NumberingService(s).next_number(row["doc_type"], world.company_x)
    assert number == "INV/0002"


async def test_active_company_header(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    other = await _create(client, h, world.company_y)
    x = {**h, "X-Company-Id": str(world.company_x)}
    url = f"{API}/series/{other['id']}"
    assert _err(await client.get(url, headers=x)) == (404, "record.not_found")
    res = await client.patch(url, json={"active": False}, headers={**x, "If-Match": "1"})
    assert _err(res) == (404, "record.not_found")
    listed = await client.get(
        f"{API}/series", params={"company_id": str(world.company_y)}, headers=x
    )
    assert listed.json()["items"] == []
    post = await client.post(f"{API}/series", json=_body(world.company_y), headers=x)
    assert _err(post) == (422, "request.invalid")
    body = {"company_id": str(world.company_y), "pattern": "{SEQ}"}
    assert _err(await client.post(f"{API}/preview", json=body, headers=x)) == (
        422,
        "request.invalid",
    )


async def test_data_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    company = await _create(client, admin, world.company_x)
    mine = await _create(client, admin, world.company_x, branch_id=str(world.branch_a))
    theirs = await _create(client, admin, world.company_x, branch_id=str(world.branch_b))
    other = await _create(client, admin, world.company_y)
    spec = ScopeSpec(company_id=world.company_x, branch_id=world.branch_a)
    h = await _hdr(app, client, admin_engine, world, scopes=[spec])

    # Cabang-terbatas: seri company (branch NULL) tidak terlihat/tertulis, seperti gudang.
    items = (await client.get(f"{API}/series", headers=h)).json()["items"]
    assert [s["id"] for s in items] == [mine["id"]]
    for hidden in (company, theirs, other):
        url = f"{API}/series/{hidden['id']}"
        assert (await client.get(url, headers=h)).status_code == 404
        res = await client.patch(url, json={"active": False}, headers={**h, "If-Match": "1"})
        assert res.status_code == 404
    for body in (
        _body(world.company_x),
        _body(world.company_x, branch_id=str(world.branch_b)),
        _body(world.company_y),
    ):
        res = await client.post(f"{API}/series", json=body, headers=h)
        assert _err(res) == (403, "scope.denied")
    await _create(client, h, world.company_x, branch_id=str(world.branch_a))
    for body in (
        {"company_id": str(world.company_y), "pattern": "{SEQ}"},
        {"company_id": str(world.company_x), "pattern": "{SEQ}", "branch_id": str(world.branch_b)},
    ):
        res = await client.post(f"{API}/preview", json=body, headers=h)
        assert _err(res) == (404, "record.not_found")

    # Penerbitan tidak ikut dibatasi scope seri: cabang tetap memakai seri company.
    user_scope = DataScope.from_rows([(world.company_x, world.branch_a, None)])
    async with factory() as s:
        with tenant_context(world.tenant_id, user_id=world.owner_id, scope=user_scope):
            number = await NumberingService(s).next_number(
                company["doc_type"], world.company_x, world.branch_a
            )
    assert number == "INV/0001"


async def test_company_scope_and_unfiltered_list_stay_in_company(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world)
    company = await _create(client, admin, world.company_x)
    branch = await _create(client, admin, world.company_x, branch_id=str(world.branch_b))
    other = await _create(client, admin, world.company_y)
    full = await _hdr(
        app, client, admin_engine, world, scopes=[ScopeSpec(company_id=world.company_x)]
    )
    # Scope company penuh (bukan scope_all) dan X-Company-Id, keduanya tanpa filter query.
    for headers in (full, {**admin, "X-Company-Id": str(world.company_x)}):
        res = await client.get(f"{API}/series", params={"page_size": 200}, headers=headers)
        listed = {s["id"] for s in res.json()["items"]}
        assert {company["id"], branch["id"]} <= listed and other["id"] not in listed
        assert {s["company_id"] for s in res.json()["items"]} == {str(world.company_x)}


async def test_patch_noop_and_null_fields(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    res = await client.post(f"{API}/series", json=_body(world.company_x), headers=h)
    assert res.headers["etag"] == '"1"'
    url = f"{API}/series/{res.json()['id']}"
    im = {**h, "If-Match": "1"}
    for name in ("pattern", "reset_period", "gapless", "active"):
        assert _err(await client.patch(url, json={name: None}, headers=im)) == (
            422,
            "request.invalid",
        )
    empty = await client.patch(url, json={}, headers=im)
    assert empty.status_code == 200 and empty.json() == res.json()


async def test_preview_creates_no_series_or_audit_row(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)

    async def rows() -> list[int]:
        async with admin_engine.connect() as conn:
            return [
                await conn.scalar(
                    text(f"SELECT count(*) FROM {table} WHERE tenant_id = :t"),  # noqa: S608
                    {"t": world.tenant_id},
                )
                for table in ("number_series", "number_series_counters", "audit_log")
            ]

    before = await rows()
    body = {"company_id": str(world.company_x), "pattern": "{COMPANY}/{SEQ}"}
    assert (await client.post(f"{API}/preview", json=body, headers=h)).status_code == 200
    assert await rows() == before


async def test_new_conflicts_and_unknown_fields(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    row = await _create(client, h, world.company_x)
    url = f"{API}/series/{row['id']}"
    for method, path, body in (
        ("PATCH", url, {"doc_type": "x"}),
        (
            "POST",
            f"{API}/preview",
            {"company_id": str(world.company_x), "pattern": "{SEQ}", "x": 1},
        ),
    ):
        res = await client.request(method, path, json=body, headers={**h, "If-Match": "1"})
        assert _err(res) == (422, "request.invalid")
    async with scope(factory, world.tenant_id) as s:
        await NumberingService(s).next_number(row["doc_type"], world.company_x)
    same = _body(world.company_x, doc_type=row["doc_type"], active=False)
    en = {**h, "Accept-Language": "en"}
    res = await client.post(f"{API}/series", json=same, headers=en)
    assert _err(res) == (409, "numbering.pattern_reused")
    assert "prefix" in res.json()["detail"]
    other = await _create(
        client, h, world.company_x, doc_type=row["doc_type"], pattern="B/{SEQ}", active=False
    )
    res = await client.patch(
        f"{API}/series/{other['id']}", json={"active": True}, headers={**h, "If-Match": "1"}
    )
    assert _err(res) == (409, "numbering.series_exists")
    async with scope(factory, world.tenant_id) as s:
        await NumberingService(s).next_number(row["doc_type"], world.company_x)
        res = await client.patch(url, json={"active": False}, headers={**h, "If-Match": "1"})
        assert _err(res) == (409, "numbering.series_busy")
