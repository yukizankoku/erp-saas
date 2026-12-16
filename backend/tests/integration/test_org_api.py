# ruff: noqa: F811
"""API HTTP `/api/v1/org/*` pada PostgreSQL+RLS: akses, isolasi, company aktif, versi, scope.

Isolasi lintas-tenant per rute juga diuji harness (`tests/isolation/specs.py`); di sini perilaku
fungsional endpoint.
"""

import json
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.ids import uuid7
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import World, add_member, build_world, tenant_headers
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_iam import app, client, factory, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/org"
ALL = [
    f"org.{m}.{a}" for m in ("company", "branch", "warehouse") for a in ("view", "create", "edit")
]
ALL.append("org.company.configure")


async def _hdr(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World,
    perms: list[str] | None = None, *, scopes: list[ScopeSpec] | None = None, **extra: str,
) -> dict[str, str]:  # fmt: skip
    user_id, email, *_ = await add_member(
        admin, world.tenant_id, permissions=ALL if perms is None else perms,
        scope_all=scopes is None, scopes=scopes,
    )  # fmt: skip
    return await tenant_headers(app, client, user_id, email, world.tenant_id, **extra)


def _code(r: httpx.Response) -> str:
    return str(r.json()["code"])


def _items(r: httpx.Response) -> set[str]:
    assert r.status_code == 200, r.text
    return {i["id"] for i in r.json()["items"]}


async def test_requires_token_and_permission(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    assert (await client.get(f"{API}/companies")).status_code == 401
    h = await _hdr(app, client, admin_engine, world, ["org.company.view"])
    assert (await client.get(f"{API}/companies", headers=h)).status_code == 200
    assert (await client.get(f"{API}/branches", headers=h)).status_code == 403
    body = {"code": "N", "legal_name": "PT N"}
    denied = await client.post(f"{API}/companies", json=body, headers=h)
    assert (denied.status_code, _code(denied)) == (403, "permission.denied")
    no_edit = await client.patch(
        f"{API}/companies/{world.company_x}", json={}, headers={**h, "If-Match": "1"}
    )
    assert no_edit.status_code == 403


async def test_company_crud_etag_and_settings(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    created = await client.post(
        f"{API}/companies",
        json={"code": "NEW", "legal_name": "PT Baru", "npwp": "01.234.567.8-901.000"},
        headers=h,
    )
    assert created.status_code == 201, created.text
    company = created.json()
    assert company["npwp"] == "012345678901000" and created.headers["etag"] == '"1"'
    got = await client.get(f"{API}/companies/{company['id']}", headers=h)
    assert got.json() == company
    url = f"{API}/companies/{company['id']}"

    patched = await client.patch(
        url, json={"legal_name": "PT Baru Jaya"}, headers={**h, "If-Match": '"1"'}
    )
    assert patched.status_code == 200 and patched.json()["version"] == 2
    assert patched.headers["etag"] == '"2"'

    s1 = await client.patch(
        f"{url}/settings",
        json={"settings": {"a": 1, "b": {"x": 1}}},
        headers={**h, "If-Match": "2"},
    )
    assert s1.status_code == 200, s1.text
    s2 = await client.patch(
        f"{url}/settings", json={"settings": {"b": 2}}, headers={**h, "If-Match": "3"}
    )
    assert s2.json()["settings"] == {"a": 1, "b": 2} and s2.json()["version"] == 4
    # settings tidak bisa diubah lewat PATCH company biasa
    extra = await client.patch(url, json={"settings": {"z": 1}}, headers={**h, "If-Match": "4"})
    assert extra.status_code == 422  # extra="forbid"


async def test_settings_needs_configure_permission(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, ["org.company.view", "org.company.edit"])
    r = await client.patch(
        f"{API}/companies/{world.company_x}/settings",
        json={"settings": {"a": 1}},
        headers={**h, "If-Match": "1"},
    )
    assert r.status_code == 403
    too_many = {"settings": {f"k{i}": 1 for i in range(51)}}
    h2 = await _hdr(app, client, admin_engine, world)
    big = await client.patch(
        f"{API}/companies/{world.company_x}/settings",
        json=too_many,
        headers={**h2, "If-Match": "1"},
    )
    assert (big.status_code, _code(big)) == (422, "request.invalid")


async def test_cross_tenant_get_and_patch_are_404(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    other = await build_world(admin_engine)
    h = await _hdr(app, client, admin_engine, other)
    for path in (
        f"companies/{world.company_x}",
        f"branches/{world.branch_a}",
        f"warehouses/{world.wh_a}",
    ):
        assert (await client.get(f"{API}/{path}", headers=h)).status_code == 404, path
        r = await client.patch(f"{API}/{path}", json={}, headers={**h, "If-Match": "1"})
        assert r.status_code == 404, path
    listed = await client.get(f"{API}/companies", headers=h)
    assert str(world.company_x) not in _items(listed)


async def test_active_company_changes_default_lists(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    both = {str(world.company_x), str(world.company_y)}
    for hh in (
        h,
        {**h, "X-Company-Id": str(world.company_x)},
        {**h, "X-Company-Id": str(world.company_y)},
    ):
        assert _items(await client.get(f"{API}/companies", headers=hh)) >= both  # tetap tampil
    ax = {**h, "X-Company-Id": str(world.company_x)}
    ay = {**h, "X-Company-Id": str(world.company_y)}
    assert _items(await client.get(f"{API}/branches", headers=h)) == {
        str(world.branch_a), str(world.branch_b)
    }  # fmt: skip
    assert _items(await client.get(f"{API}/branches", headers=ax)) == {
        str(world.branch_a), str(world.branch_b)
    }  # fmt: skip
    assert _items(await client.get(f"{API}/branches", headers=ay)) == set()
    assert len(_items(await client.get(f"{API}/warehouses", headers=ax))) == 3
    assert _items(await client.get(f"{API}/warehouses", headers=ay)) == set()
    # filter eksplisit company_id tetap dibatasi company aktif (irisan)
    cross = await client.get(
        f"{API}/branches", params={"company_id": str(world.company_x)}, headers=ay
    )
    assert _items(cross) == set()
    explicit = await client.get(
        f"{API}/branches", params={"company_id": str(world.company_x)}, headers=h
    )
    assert len(_items(explicit)) == 2
    # company aktif milik tenant lain / tidak ada → ditolak
    bad = await client.get(f"{API}/branches", headers={**h, "X-Company-Id": str(uuid7())})
    assert (bad.status_code, _code(bad)) == (403, "company.access_denied")


async def test_pagination(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    page = await client.get(f"{API}/branches", params={"page_size": 1}, headers=h)
    assert len(page.json()["items"]) == 1 and page.json()["has_more"] is True
    assert (
        await client.get(f"{API}/branches", params={"page_size": 0}, headers=h)
    ).status_code == 422
    assert (await client.get(f"{API}/branches", params={"page": 0}, headers=h)).status_code == 422


async def test_version_conflict_and_missing_if_match(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    for path in (
        f"companies/{world.company_x}",
        f"branches/{world.branch_a}",
        f"warehouses/{world.wh_a}",
    ):
        url = f"{API}/{path}"
        missing = await client.patch(url, json={}, headers=h)
        assert (missing.status_code, _code(missing)) == (428, "record.precondition_required")
        junk = await client.patch(url, json={}, headers={**h, "If-Match": "abc"})
        assert junk.status_code == 428
        stale = await client.patch(url, json={}, headers={**h, "If-Match": "99"})
        assert (stale.status_code, _code(stale)) == (409, "record.version_conflict")
    url = f"{API}/branches/{world.branch_a}"
    ok = await client.patch(url, json={"name": "Satu"}, headers={**h, "If-Match": "1"})
    assert ok.status_code == 200
    again = await client.patch(url, json={"name": "Dua"}, headers={**h, "If-Match": "1"})
    assert (again.status_code, _code(again)) == (409, "record.version_conflict")
    assert (await client.get(url, headers=h)).json()["name"] == "Satu"


async def test_validation_errors_are_422(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    base = {"code": "V1", "legal_name": "PT V"}
    for bad in (
        {"npwp": "123"},
        {"timezone": "Mars/Olympus"},
        {"timezone": "localtime"},
        {"functional_currency": "idr1"},
        {"fiscal_year_start_month": 13},
        {"default_language": "fr"},
    ):
        r = await client.post(f"{API}/companies", json={**base, **bad}, headers=h)
        assert (r.status_code, _code(r)) == (422, "request.invalid"), bad
    h1 = {**h, "If-Match": "1"}
    url = f"{API}/companies/{world.company_x}"
    assert (await client.patch(url, json={"legal_name": None}, headers=h1)).status_code == 422
    assert (await client.patch(url, json={"npwp": "x"}, headers=h1)).status_code == 422
    assert (await client.patch(url, json={"npwp": None}, headers=h1)).status_code == 200
    r = await client.post(
        f"{API}/branches",
        json={"company_id": str(world.company_x), "code": "BT", "name": "B", "timezone": "Foo/Bar"},
        headers=h,
    )
    assert r.status_code == 422


async def test_references_and_codes(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    ghost = await client.post(
        f"{API}/branches", json={"company_id": str(uuid7()), "code": "G", "name": "G"}, headers=h
    )
    assert (ghost.status_code, _code(ghost)) == (422, "record.reference_invalid")
    br = await client.post(
        f"{API}/branches",
        json={"company_id": str(world.company_y), "code": "BY", "name": "By"},
        headers=h,
    )
    assert br.status_code == 201
    wh = {"company_id": str(world.company_x), "code": "W1", "name": "W"}
    wrong = await client.post(
        f"{API}/warehouses", json={**wh, "branch_id": br.json()["id"]}, headers=h
    )
    assert (wrong.status_code, _code(wrong)) == (422, "record.reference_invalid")
    linked = await client.post(
        f"{API}/warehouses", json={**wh, "branch_id": str(world.branch_a)}, headers=h
    )
    assert linked.status_code == 201 and linked.json()["branch_id"] == str(world.branch_a)
    wid = linked.json()["id"]
    bad = await client.patch(
        f"{API}/warehouses/{wid}",
        json={"branch_id": br.json()["id"]},
        headers={**h, "If-Match": "1"},
    )
    assert (bad.status_code, _code(bad)) == (422, "record.reference_invalid")
    unlink = await client.patch(
        f"{API}/warehouses/{wid}", json={"branch_id": None}, headers={**h, "If-Match": "1"}
    )
    assert unlink.status_code == 200 and unlink.json()["branch_id"] is None
    dup = await client.post(f"{API}/warehouses", json=wh, headers=h)
    assert (dup.status_code, _code(dup)) == (409, "org.code_conflict")
    dup_co = await client.post(
        f"{API}/companies", json={"code": "X", "legal_name": "dup"}, headers=h
    )
    assert (dup_co.status_code, _code(dup_co)) == (409, "org.code_conflict")


async def test_scope_limits_reads_and_writes(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(
        app, client, admin_engine, world,
        scopes=[ScopeSpec(world.company_x, branch_id=world.branch_a)],
    )  # fmt: skip
    companies = _items(await client.get(f"{API}/companies", headers=h))
    assert companies == {str(world.company_x)}
    assert _items(await client.get(f"{API}/branches", headers=h)) == {str(world.branch_a)}
    assert (await client.get(f"{API}/branches/{world.branch_b}", headers=h)).status_code == 404
    denied = await client.patch(
        f"{API}/branches/{world.branch_b}", json={"name": "x"}, headers={**h, "If-Match": "1"}
    )
    assert denied.status_code == 404
    make = await client.post(
        f"{API}/branches",
        json={"company_id": str(world.company_y), "code": "ZZ", "name": "Z"},
        headers=h,
    )
    assert (make.status_code, _code(make)) == (403, "scope.denied")
    make_b = await client.post(
        f"{API}/warehouses",
        json={
            "company_id": str(world.company_x),
            "branch_id": str(world.branch_b),
            "code": "ZB",
            "name": "Z",
        },
        headers=h,
    )
    assert (make_b.status_code, _code(make_b)) == (403, "scope.denied")
    mk_co = await client.post(
        f"{API}/companies", json={"code": "SC", "legal_name": "Scoped"}, headers=h
    )
    assert (mk_co.status_code, _code(mk_co)) == (403, "scope.denied")
    # company aktif di luar scope ditolak
    out = await client.get(f"{API}/branches", headers={**h, "X-Company-Id": str(world.company_y)})
    assert (out.status_code, _code(out)) == (403, "company.access_denied")


async def test_settings_limits_depth_merged_nan_nul(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    url = f"{API}/companies/{world.company_x}"

    async def patch(content: str, version: int) -> httpx.Response:
        return await client.patch(
            f"{url}/settings",
            content=content,
            headers={**h, "If-Match": str(version), "Content-Type": "application/json"},
        )

    deep: Any = 1
    for _ in range(5):  # dict teratas + 5 level = 6 > 5
        deep = {"n": deep}
    r = await patch(json.dumps({"settings": {"a": deep}}), 1)
    assert (r.status_code, _code(r)) == (422, "request.invalid")
    ok = await patch(json.dumps({"settings": {"a": {"b": {"c": {"d": 1}}}}}), 1)  # 5 level
    assert ok.status_code == 200, ok.text
    for bad in ('{"settings": {"a": NaN}}', '{"settings": {"a": Infinity}}'):
        assert (await patch(bad, 2)).status_code == 422
    for bad in ('{"settings": {"a": "x\\u0000y"}}', '{"settings": {"a\\u0000": 1}}'):
        assert (await patch(bad, 2)).status_code == 422
    assert (await patch('{"settings": {"a": "\\ud800"}}', 2)).status_code == 422
    # batas pada hasil gabungan: 2 patch kecil (<= 50 kunci) yang jika digabung > 50
    first = await patch(json.dumps({"settings": {f"p{i}": 1 for i in range(30)}}), 2)
    assert first.status_code == 200, first.text
    merged = await patch(json.dumps({"settings": {f"q{i}": 1 for i in range(30)}}), 3)
    assert (merged.status_code, _code(merged)) == (422, "request.invalid")
    got = await client.get(url, headers=h)  # company tetap bisa dibaca
    assert got.status_code == 200
    extra = await client.patch(
        f"{url}/settings", json={"settings": {}, "x": 1}, headers={**h, "If-Match": "3"}
    )
    assert extra.status_code == 422


async def test_nul_in_text_fields_and_extra_fields_are_422(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    r = await client.post(
        f"{API}/companies", json={"code": "N1", "legal_name": "PT\u0000X"}, headers=h
    )
    assert r.status_code == 422
    r = await client.post(
        f"{API}/branches",
        json={"company_id": str(world.company_x), "code": "N2", "name": "B", "address": "a\u0000"},
        headers=h,
    )
    assert r.status_code == 422
    r = await client.post(
        f"{API}/companies", json={"code": "N3", "legal_name": "X", "tenant_id": "x"}, headers=h
    )
    assert r.status_code == 422


async def test_page_upper_bound_and_dependency_order(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    r = await client.get(f"{API}/branches", params={"page": 10_001}, headers=h)
    assert r.status_code == 422
    r = await client.get(f"{API}/branches", params={"page": 10_000}, headers=h)
    assert r.status_code == 200 and r.json()["items"] == []
    # tanpa token → 401 walau If-Match hilang; tanpa permission → 403 walau If-Match hilang
    assert (await client.patch(f"{API}/branches/{world.branch_a}", json={})).status_code == 401
    h2 = await _hdr(app, client, admin_engine, world, ["org.branch.view"])
    r = await client.patch(f"{API}/branches/{world.branch_a}", json={}, headers=h2)
    assert r.status_code == 403


async def test_company_write_requires_full_company_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    branch_only = await _hdr(
        app, client, admin_engine, world,
        scopes=[ScopeSpec(world.company_x, branch_id=world.branch_a)],
    )  # fmt: skip
    url = f"{API}/companies/{world.company_x}"
    p = await client.patch(url, json={"legal_name": "X"}, headers={**branch_only, "If-Match": "1"})
    assert (p.status_code, _code(p)) == (403, "scope.denied")
    s = await client.patch(
        f"{url}/settings", json={"settings": {"a": 1}}, headers={**branch_only, "If-Match": "1"}
    )
    assert (s.status_code, _code(s)) == (403, "scope.denied")
    assert (await client.get(url, headers=branch_only)).json()["version"] == 1
    full = await _hdr(app, client, admin_engine, world, scopes=[ScopeSpec(world.company_x)])
    ok = await client.patch(url, json={"legal_name": "OK"}, headers={**full, "If-Match": "1"})
    assert ok.status_code == 200
    ok2 = await client.patch(
        f"{url}/settings", json={"settings": {"a": 1}}, headers={**full, "If-Match": "2"}
    )
    assert ok2.status_code == 200
    # company di luar scope sama sekali → 404 (bukan 403)
    other = await client.patch(
        f"{API}/companies/{world.company_y}", json={}, headers={**full, "If-Match": "1"}
    )
    assert other.status_code == 404


async def test_create_must_match_active_company(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, **{"X-Company-Id": str(world.company_x)})
    r = await client.post(
        f"{API}/branches",
        json={"company_id": str(world.company_y), "code": "MM", "name": "M"},
        headers=h,
    )
    assert (r.status_code, _code(r)) == (422, "request.invalid")
    r = await client.post(
        f"{API}/warehouses",
        json={"company_id": str(world.company_y), "code": "MM", "name": "M"},
        headers=h,
    )
    assert (r.status_code, _code(r)) == (422, "request.invalid")
    ok = await client.post(
        f"{API}/branches",
        json={"company_id": str(world.company_x), "code": "MM", "name": "M"},
        headers=h,
    )
    assert ok.status_code == 201
