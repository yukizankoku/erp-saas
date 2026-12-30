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
from tests.integration.test_attachments import att_tables  # noqa: F401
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


async def _choices(client: httpx.AsyncClient, h: dict[str, str], **q: object) -> list[Any]:
    r = await client.get(f"{API}/companies/choices", headers=h, params=q)  # type: ignore[arg-type]
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


async def test_company_choices_need_membership_only_and_expose_code_and_name(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    assert (await client.get(f"{API}/companies/choices")).status_code == 401
    owner = await _hdr(app, client, admin_engine, world)
    secret = {"npwp": "012345678901000", "address": "Jalan Rahasia 1"}
    body = {"code": "RHS", "legal_name": "PT Rahasia", **secret}
    made = await client.post(f"{API}/companies", json=body, headers=owner)
    assert made.status_code == 201, made.text
    h = await _hdr(app, client, admin_engine, world, [])  # anggota tanpa izin apa pun
    items = await _choices(client, h)
    assert {str(world.company_x), str(world.company_y)} <= {i["id"] for i in items}
    assert {"id": made.json()["id"], "code": "RHS", "legal_name": "PT Rahasia"} in items
    assert all(set(i) == {"id", "code", "legal_name"} for i in items)
    # Data lengkapnya tetap butuh izin.
    for path in ("companies", f"companies/{made.json()['id']}"):
        assert (await client.get(f"{API}/{path}", headers=h)).status_code == 403
    # Tidak bisa dipakai menebak field yang tidak dikirim: parameter saringan tidak berpengaruh.
    for q in ({"q": "01234"}, {"filter[npwp]": "000000000000000"}, {"sort": "npwp"}):
        assert await _choices(client, h, **q) == items
    # Pilihan basi (company lain tenant / terhapus) tidak menggagalkan pemilih.
    assert await _choices(client, {**h, "X-Company-Id": str(uuid7())}) == items
    first = await client.get(
        f"{API}/companies/choices", headers=h, params={"page": 1, "page_size": 1}
    )
    assert first.json()["items"] == items[:1] and first.json()["has_more"] is True


async def test_company_choices_stay_within_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    x = {str(world.company_x)}
    for scopes, expected in (
        ([ScopeSpec(world.company_x)], x),
        ([ScopeSpec(world.company_x, branch_id=world.branch_a)], x),
        ([ScopeSpec(world.company_x, warehouse_id=world.wh_a)], x),
        ([], set()),
    ):
        h = await _hdr(app, client, admin_engine, world, [], scopes=scopes)
        assert {i["id"] for i in await _choices(client, h)} == expected
        # Yang ditawarkan pemilih memang bisa dipakai sebagai company aktif.
        for company in (world.company_x, world.company_y):
            hh = {**h, "X-Company-Id": str(company)}
            status = (await client.get("/api/v1/modules/menu", headers=hh)).status_code
            assert status == (200 if str(company) in expected else 403)


async def test_company_choices_hide_deleted_and_other_tenants(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    owner = await _hdr(app, client, admin_engine, world, [*ALL, "org.company.delete"])
    made = await client.post(
        f"{API}/companies", json={"code": "DEL", "legal_name": "PT Hapus"}, headers=owner
    )
    gone = made.json()["id"]
    h = await _hdr(app, client, admin_engine, world, [])
    assert gone in {i["id"] for i in await _choices(client, h)}
    r = await client.delete(f"{API}/companies/{gone}", headers={**owner, "If-Match": "1"})
    assert r.status_code == 204, r.text
    assert gone not in {i["id"] for i in await _choices(client, h)}
    other = await build_world(admin_engine)
    theirs = await _hdr(app, client, admin_engine, other, [])
    seen = {i["id"] for i in await _choices(client, theirs)}
    assert seen == {str(other.company_x), str(other.company_y)}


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


async def _mk(client: httpx.AsyncClient, h: dict[str, str], path: str, body: dict[str, Any]) -> str:
    r = await client.post(f"{API}/{path}", json=body, headers=h)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def test_list_q_matches_code_and_name_case_insensitive(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    cx = str(world.company_x)
    co = await _mk(client, h, "companies", {"code": "ZQ1", "legal_name": "PT Sumber Makmur"})
    br = await _mk(
        client, h, "branches", {"company_id": cx, "code": "ZB1", "name": "Cabang Surabaya"}
    )
    wh = await _mk(
        client, h, "warehouses", {"company_id": cx, "code": "ZW1", "name": "Gudang Surabaya"}
    )
    for path, hit, code in (
        ("companies", co, "zq1"),
        ("branches", br, "zb1"),
        ("warehouses", wh, "zw1"),
    ):
        by_code = await client.get(f"{API}/{path}", params={"q": code}, headers=h)
        assert _items(by_code) == {hit}, path
        word = {"companies": "SUMBER mak", "branches": "SURABAYA", "warehouses": "surabaya"}[path]
        by_name = await client.get(f"{API}/{path}", params={"q": f"  {word}  "}, headers=h)
        assert _items(by_name) == {hit}, path
        none = await client.get(f"{API}/{path}", params={"q": "tidak-ada-xyz"}, headers=h)
        assert _items(none) == set() and none.json()["has_more"] is False
        for blank in ("", "   "):
            allr = await client.get(f"{API}/{path}", params={"q": blank}, headers=h)
            unfiltered = await client.get(f"{API}/{path}", headers=h)
            assert _items(allr) == _items(unfiltered) and len(_items(allr)) > 1


async def test_list_q_wildcards_are_literal(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    cx = str(world.company_x)
    pct = await _mk(client, h, "branches", {"company_id": cx, "code": "P1", "name": "Diskon 100%"})
    und = await _mk(client, h, "branches", {"company_id": cx, "code": "U_1", "name": "Satu_Dua"})
    bsl = await _mk(client, h, "branches", {"company_id": cx, "code": "S1", "name": r"A\B"})
    await _mk(client, h, "branches", {"company_id": cx, "code": "UX1", "name": "SatuXDua"})
    for q, expected in (("%", {pct}), ("_", {und}), ("u_1", {und}), ("\\", {bsl}), ("100%", {pct})):
        r = await client.get(f"{API}/branches", params={"q": q}, headers=h)
        assert _items(r) == expected, q
    wh = await _mk(client, h, "warehouses", {"company_id": cx, "code": "W%1", "name": "W"})
    r = await client.get(f"{API}/warehouses", params={"q": "%"}, headers=h)
    assert _items(r) == {wh}


async def test_list_q_too_long_is_422_and_boundary_ok(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    for path in ("companies", "branches", "warehouses"):
        ok = await client.get(f"{API}/{path}", params={"q": "a" * 100}, headers=h)
        assert ok.status_code == 200, path
        padded = await client.get(f"{API}/{path}", params={"q": " " + "a" * 100 + " "}, headers=h)
        assert padded.status_code == 200, path  # dipangkas dulu, baru dicek panjang
        bad = await client.get(f"{API}/{path}", params={"q": "a" * 101}, headers=h)
        assert (bad.status_code, _code(bad)) == (422, "request.invalid"), path


async def test_list_q_does_not_leak_across_tenants(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    other = await build_world(admin_engine)
    h = await _hdr(app, client, admin_engine, other)
    # kode/nama data tenant `world` ("A", "WA", "Cabang A", "PT X") ada juga di `other`,
    # jadi hasil harus persis milik `other`, tidak pernah id milik `world`.
    mine = {
        "companies": {str(other.company_x)},
        "branches": {str(other.branch_a)},
        "warehouses": {str(other.wh_a)},
    }
    theirs = {
        "companies": {str(world.company_x)},
        "branches": {str(world.branch_a)},
        "warehouses": {str(world.wh_a)},
    }
    for path, q in (("companies", "PT X"), ("branches", "Cabang A"), ("warehouses", "WA")):
        got = _items(await client.get(f"{API}/{path}", params={"q": q}, headers=h))
        assert got == mine[path] and not got & theirs[path], path


async def test_warehouse_branch_filter_and_combinations(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    cx, ba = str(world.company_x), str(world.branch_a)
    extra = await _mk(
        client, h, "warehouses",
        {"company_id": cx, "branch_id": ba, "code": "WA2", "name": "Gudang Dua"},
    )  # fmt: skip
    url = f"{API}/warehouses"
    r = await client.get(url, params={"branch_id": ba}, headers=h)
    assert _items(r) == {str(world.wh_a), extra}
    assert [i["code"] for i in r.json()["items"]] == ["WA", "WA2"]  # urut code, id
    r = await client.get(url, params={"branch_id": ba, "q": "wa2"}, headers=h)
    assert _items(r) == {extra}
    r = await client.get(url, params={"branch_id": ba, "q": "WB"}, headers=h)
    assert _items(r) == set()
    r = await client.get(
        url, params={"company_id": cx, "branch_id": str(world.branch_b)}, headers=h
    )
    assert _items(r) == {str(world.wh_b)}
    r = await client.get(
        url, params={"company_id": str(world.company_y), "branch_id": ba, "q": "WA"}, headers=h
    )
    assert _items(r) == set()  # company tak cocok dengan cabang
    r = await client.get(url, params={"company_id": cx, "q": "w"}, headers=h)
    assert len(_items(r)) == 4
    # paginasi tetap berlaku di atas filter
    p1 = await client.get(url, params={"q": "w", "page_size": 3}, headers=h)
    p2 = await client.get(url, params={"q": "w", "page_size": 3, "page": 2}, headers=h)
    assert len(p1.json()["items"]) == 3 and p1.json()["has_more"] is True
    assert len(p2.json()["items"]) == 1 and p2.json()["has_more"] is False
    assert (await client.get(url, params={"branch_id": "bukan-uuid"}, headers=h)).status_code == 422


async def test_company_list_keeps_id_desc_order_with_and_without_q(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    for code in ("ORD1", "ORD2", "ORD3"):
        await _mk(client, h, "companies", {"code": code, "legal_name": f"PT Urut {code}"})
    for params in ({}, {"q": "urut"}):
        r = await client.get(f"{API}/companies", params=params, headers=h)
        ids = [i["id"] for i in r.json()["items"]]
        assert ids == sorted(ids, reverse=True), params


DEL = [f"org.{m}.delete" for m in ("company", "branch", "warehouse")]


async def test_soft_delete_requires_permission_and_if_match(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)  # tanpa izin delete
    wh = await _mk(
        client, h, "warehouses", {"company_id": str(world.company_x), "code": "D1", "name": "D"}
    )
    denied = await client.delete(f"{API}/warehouses/{wh}", headers={**h, "If-Match": "1"})
    assert (denied.status_code, _code(denied)) == (403, "permission.denied")
    hd = await _hdr(app, client, admin_engine, world, [*ALL, *DEL])
    no_match = await client.delete(f"{API}/warehouses/{wh}", headers=hd)
    assert no_match.status_code == 428
    stale = await client.delete(f"{API}/warehouses/{wh}", headers={**hd, "If-Match": "9"})
    assert stale.status_code == 409
    ok = await client.delete(f"{API}/warehouses/{wh}", headers={**hd, "If-Match": "1"})
    assert ok.status_code == 204 and ok.content == b""
    assert (await client.get(f"{API}/warehouses/{wh}", headers=hd)).status_code == 404
    again = await client.delete(f"{API}/warehouses/{wh}", headers={**hd, "If-Match": "2"})
    assert again.status_code == 404


async def test_soft_delete_parent_in_use_then_recycle_restore(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    att_tables: None,  # hapus company ikut menyembunyikan lampirannya
) -> None:
    hd = await _hdr(app, client, admin_engine, world, [*ALL, *DEL, "core.recycle.restore"])
    co = await _mk(client, hd, "companies", {"code": uuid7().hex[-10:], "legal_name": "PT Hapus"})
    br = await _mk(client, hd, "branches", {"company_id": co, "code": "B", "name": "B"})
    wh = await _mk(
        client, hd, "warehouses", {"company_id": co, "branch_id": br, "code": "W", "name": "W"}
    )
    in_use = await client.delete(f"{API}/companies/{co}", headers={**hd, "If-Match": "1"})
    assert (in_use.status_code, _code(in_use)) == (409, "record.in_use")
    # company aktif lain (X-Company-Id) tidak boleh menyembunyikan anak company yang dihapus
    other = {**hd, "If-Match": "1", "X-Company-Id": str(world.company_x)}
    hidden = await client.delete(f"{API}/companies/{co}", headers=other)
    assert (hidden.status_code, _code(hidden)) == (409, "record.in_use")
    b_use = await client.delete(f"{API}/branches/{br}", headers={**hd, "If-Match": "1"})
    assert (b_use.status_code, _code(b_use)) == (409, "record.in_use")
    for path, rid in (("warehouses", wh), ("branches", br), ("companies", co)):
        r = await client.delete(f"{API}/{path}/{rid}", headers={**hd, "If-Match": "1"})
        assert r.status_code == 204, (path, r.text)
    assert co not in _items(await client.get(f"{API}/companies", headers=hd))
    restored = await client.post(f"/api/v1/recycle-bin/companies/{co}/restore", headers=hd)
    assert restored.status_code == 200, restored.text
    assert co in _items(await client.get(f"{API}/companies", headers=hd))


async def test_soft_delete_respects_write_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    full = await _hdr(app, client, admin_engine, world, [*ALL, *DEL])
    co = await _mk(client, full, "companies", {"code": uuid7().hex[-10:], "legal_name": "PT S"})
    other = {"company_id": str(world.company_x), "branch_id": str(world.branch_b)}
    wh_other = await _mk(
        client, full, "warehouses", {**other, "code": uuid7().hex[-10:], "name": "W"}
    )
    wh_company = await _mk(
        client,
        full,
        "warehouses",
        {"company_id": str(world.company_x), "code": uuid7().hex[-10:], "name": "W"},
    )
    branch_only = await _hdr(
        app, client, admin_engine, world, [*ALL, *DEL],
        scopes=[ScopeSpec(world.company_x, branch_id=world.branch_a)],
    )  # fmt: skip
    v1 = {**branch_only, "If-Match": "1"}
    # di luar scope baca → 404; terlihat tapi tak boleh ditulis → 403 scope.denied
    assert (await client.delete(f"{API}/companies/{co}", headers=v1)).status_code == 404
    assert (await client.delete(f"{API}/warehouses/{wh_other}", headers=v1)).status_code == 404
    # gudang level company tak terlihat oleh scope cabang → 404
    assert (await client.delete(f"{API}/warehouses/{wh_company}", headers=v1)).status_code == 404
    # company terlihat (scope cabang) tetapi tak boleh ditulis → 403, sebelum cek anak (409)
    own = await client.delete(f"{API}/companies/{world.company_x}", headers=v1)
    assert (own.status_code, _code(own)) == (403, "scope.denied")
    for path, rid in (("companies", co), ("warehouses", wh_other), ("warehouses", wh_company)):
        assert (await client.get(f"{API}/{path}/{rid}", headers=full)).json()["version"] == 1
