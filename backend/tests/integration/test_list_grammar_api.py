# ruff: noqa: F811
"""Grammar list standar di endpoint org (UI-META-3, ADR 0019 §3): perilaku, whitelist, 10k baris."""

import time
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.iam_helpers import World
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_iam import app, client, factory, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_api import API, _code, _hdr, _items, _mk


async def _seed_companies(client: httpx.AsyncClient, h: dict[str, str]) -> dict[str, str]:
    ids = {}
    for code, cur, lang in (("G1", "IDR", "id"), ("G2", "USD", "en"), ("G3", "IDR", "en")):
        r = await client.post(
            f"{API}/companies",
            json={
                "code": code,
                "legal_name": f"PT {code}",
                "functional_currency": cur,
                "default_language": lang,
            },
            headers=h,
        )
        assert r.status_code == 201, r.text
        ids[code] = r.json()["id"]
    return ids


async def test_envelope_sort_filter_group_and_paging(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    await _seed_companies(client, h)
    url = f"{API}/companies"
    body = (await client.get(url, params={"page_size": 2}, headers=h)).json()
    assert {"items", "page", "page_size", "total", "total_exact", "has_more"} <= set(body)
    assert body["total"] >= 5 and body["total_exact"] is True and body["has_more"] is True
    assert body["groups"] is None and body["groups_truncated"] is False

    r = await client.get(url, params={"sort": "-code", "filter[code]": "x"}, headers=h)
    assert r.status_code == 422  # bentuk filter salah
    r = await client.get(url, params={"sort": "code"}, headers=h)
    codes = [c["code"] for c in r.json()["items"]]
    assert codes == sorted(codes)
    r = await client.get(url, params={"sort": "-code"}, headers=h)
    assert [c["code"] for c in r.json()["items"]] == sorted(codes, reverse=True)

    r = await client.get(url, params={"filter[default_language][eq]": "en"}, headers=h)
    assert {c["code"] for c in r.json()["items"]} == {"G2", "G3"}
    r = await client.get(url, params={"filter[functional_currency][in]": "USD"}, headers=h)
    assert {c["code"] for c in r.json()["items"]} == {"G2"}
    r = await client.get(url, params={"filter[default_language][eq]": "fr"}, headers=h)
    assert (r.status_code, _code(r)) == (422, "request.invalid")

    r = await client.get(
        url, params={"group_by": "functional_currency", "filter[default_language][eq]": "en"},
        headers=h,
    )  # fmt: skip
    got = r.json()
    assert got["groups"] == [
        {"key": "IDR", "label": "IDR", "count": 1},
        {"key": "USD", "label": "USD", "count": 1},
    ]
    assert got["total"] == 2 and got["groups_truncated"] is False

    p1 = await client.get(url, params={"page_size": 2, "sort": "code"}, headers=h)
    p2 = await client.get(url, params={"page_size": 2, "sort": "code", "page": 2}, headers=h)
    ids = [c["id"] for c in p1.json()["items"] + p2.json()["items"]]
    assert len(set(ids)) == 4


async def test_field_not_allowed_is_identical_for_every_reason(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    url = f"{API}/companies"
    cases = {
        "sort": ["npwp", "tidak_ada", "id", "address", "-logo_key"],
        "group_by": ["npwp", "legal_name", "tidak_ada", "id"],
        "filter[npwp][eq]": ["1"],
        "filter[tidak_ada][bogus]": ["1"],
        "filter[legal_name][eq]": ["x"],
    }
    seen: set[tuple[int, str, str]] = set()
    for param, values in cases.items():
        for value in values:
            r = await client.get(url, params={param: value}, headers=h)
            assert (r.status_code, _code(r)) == (422, "list.field_not_allowed"), (param, value)
            body = r.json()
            assert body["errors"][0]["loc"] == ["query", param]
            seen.add((r.status_code, body["title"], body["detail"]))
    assert len(seen) == 1  # hanya `loc` yang berbeda


async def test_legacy_params_still_compose_with_grammar(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    cx = str(world.company_x)
    r = await client.get(
        f"{API}/warehouses",
        params={"company_id": cx, "branch_id": str(world.branch_a), "q": "wa", "sort": "-code"},
        headers=h,
    )
    assert _items(r) == {str(world.wh_a)} and r.json()["total"] == 1
    r = await client.get(
        f"{API}/warehouses", params={"filter[branch_id][isnull]": "true"}, headers=h
    )
    assert _items(r) == {str(world.wh_x)}
    r = await client.get(
        f"{API}/warehouses",
        params={"group_by": "branch_id", "company_id": cx},
        headers=h,
    )
    counts = {g["key"]: g["count"] for g in r.json()["groups"]}
    assert counts == {str(world.branch_a): 1, str(world.branch_b): 1, None: 1}


async def test_grammar_keeps_tenant_scope_and_soft_delete(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    other = await _hdr(app, client, admin_engine, world, ["org.branch.view"])
    extra = await _mk(
        client, h, "branches",
        {"company_id": str(world.company_x), "code": "SD1", "name": "Hapus"},
    )  # fmt: skip
    async with admin_engine.begin() as conn:
        await conn.execute(
            sa.text("UPDATE branches SET deleted_at = now() WHERE id = :i"), {"i": extra}
        )
    r = await client.get(f"{API}/branches", params={"q": "SD1", "sort": "code"}, headers=h)
    assert r.json()["items"] == [] and r.json()["total"] == 0
    r = await client.get(f"{API}/branches", params={"group_by": "company_id"}, headers=other)
    assert sum(g["count"] for g in r.json()["groups"]) == r.json()["total"] == 2


@pytest.mark.perf
async def test_10k_rows_pages_fast_and_use_tenant_index(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    """10 ribu baris: halaman 1 & 100 < 300 ms (terbaik dari 3 percobaan) dan indeks tenant."""
    h = await _hdr(app, client, admin_engine, world)
    async with admin_engine.begin() as conn:
        await conn.execute(
            sa.text(
                """
                INSERT INTO warehouses (id, tenant_id, company_id, code, name)
                SELECT gen_random_uuid(), :t, :c, 'P' || lpad(g::text, 6, '0'), 'Gudang ' || g
                FROM generate_series(1, 10000) AS g
                """
            ),
            {"t": world.tenant_id, "c": world.company_x},
        )
        await conn.execute(sa.text("ANALYZE warehouses"))
    url = f"{API}/warehouses"
    params = {"company_id": str(world.company_x), "sort": "code", "page_size": 100}
    for page in (1, 100):
        best = 1e9
        for _ in range(3):
            t0 = time.perf_counter()
            r = await client.get(url, params={**params, "page": page}, headers=h)
            best = min(best, time.perf_counter() - t0)
            assert r.status_code == 200, r.text
        assert best < 0.3, (page, best)
        body = r.json()
        assert body["total"] >= 10_000 and body["total_exact"] is True and len(body["items"]) == 100
    assert body["items"][0]["code"] == "P009901"  # halaman ke-100

    # Satu tenant memegang hampir semua baris, jadi planner sah memilih Seq Scan; di sini yang
    # dibuktikan: indeks ber-awalan `tenant_id` dapat dipakai kueri grammar (bukan pilihan planner).
    async with admin_engine.connect() as conn:
        await conn.execute(sa.text("SET enable_seqscan = off"))
        plan = "\n".join(
            row[0]
            for row in await conn.execute(
                sa.text(
                    "EXPLAIN SELECT * FROM warehouses WHERE tenant_id = :t AND deleted_at IS NULL "
                    "AND company_id = :c ORDER BY code, id LIMIT 101 OFFSET 9900"
                ),
                {"t": world.tenant_id, "c": world.company_x},
            )
        )
    assert "Index Cond: ((tenant_id =" in plan and "Seq Scan" not in plan, plan


async def test_q_with_nul_byte_is_422_not_500(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world)
    r = await client.get(f"{API}/companies", params={"q": "a\x00b"}, headers=h)
    assert (r.status_code, _code(r)) == (422, "request.invalid")
    assert r.json()["errors"][0]["loc"] == ["query", "q"]
