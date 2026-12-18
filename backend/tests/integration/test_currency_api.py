# ruff: noqa: F811
"""API HTTP `/api/v1/currency/*` (PostgreSQL+RLS): izin, upsert idempoten, validasi, lookup, scope.

Isolasi lintas-tenant per rute diuji harness (`tests/isolation/specs.py`); di sini fungsional.
"""

from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_currency import currency_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/currency"
VIEW = "core.currency.view"
CONF = "core.currency.configure"


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None, currency_tables: None) -> Factory:
    return session_factory


async def _hdr(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World,
    perms: list[str], *, scopes: list[ScopeSpec] | None = None, **extra: str,
) -> dict[str, str]:  # fmt: skip
    user_id, email, *_ = await add_member(
        admin, world.tenant_id, permissions=perms, scope_all=scopes is None, scopes=scopes
    )
    return await tenant_headers(app, client, user_id, email, world.tenant_id, **extra)


def _body(day: str = "2031-05-01", rate: Any = "16000.5", **kw: Any) -> dict[str, Any]:
    return {"from_currency": "usd", "to_currency": "IDR", "rate_date": day, "rate": rate, **kw}


async def test_permissions(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    assert (await client.get(f"{API}/currencies")).status_code == 401
    none = await _hdr(app, client, admin_engine, world, [])
    view = await _hdr(app, client, admin_engine, world, [VIEW])
    conf = await _hdr(app, client, admin_engine, world, [CONF])
    for url in ("currencies", "rates"):
        assert (await client.get(f"{API}/{url}", headers=none)).status_code == 403
        assert (await client.get(f"{API}/{url}", headers=view)).status_code == 200
    lookup = {"from": "USD", "to": "USD", "on_date": "2031-05-01"}
    assert (await client.get(f"{API}/rates/lookup", params=lookup, headers=none)).status_code == 403
    # view tidak cukup untuk menulis; configure tanpa view tidak boleh membaca
    put = await client.put(f"{API}/rates", json=_body(), headers=view)
    assert (put.status_code, put.json()["code"]) == (403, "permission.denied")
    assert (await client.get(f"{API}/rates", headers=conf)).status_code == 403
    assert (await client.put(f"{API}/rates", json=_body(), headers=conf)).status_code == 200


async def test_list_currencies(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, [VIEW])
    rows = (await client.get(f"{API}/currencies", headers=h)).json()
    by_code = {c["code"]: c for c in rows}
    assert by_code["IDR"]["minor_unit"] == 0 and by_code["USD"]["minor_unit"] == 2
    assert all(c["active"] for c in rows)
    everything = await client.get(
        f"{API}/currencies", params={"include_inactive": "true"}, headers=h
    )
    assert len(everything.json()) >= len(rows)


async def test_upsert_is_idempotent_and_versioned(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, [VIEW, CONF])
    first = await client.put(f"{API}/rates", json=_body(), headers=h)
    assert first.status_code == 200, first.text
    row = first.json()
    assert row["rate"] == "16000.5000000000" and row["version"] == 1
    assert (row["from_currency"], row["to_currency"], row["rate_type"]) == (
        "USD",
        "IDR",
        "transaction",
    )
    assert row["company_id"] is None and row["source"] == "manual"

    second = await client.put(f"{API}/rates", json=_body(rate="16100"), headers=h)
    assert second.status_code == 200
    assert second.json()["id"] == row["id"] and second.json()["version"] == 2
    assert second.json()["rate"] == "16100.0000000000"

    tax = await client.put(f"{API}/rates", json=_body(rate_type="tax", rate="1"), headers=h)
    assert tax.json()["id"] != row["id"]
    listed = (await client.get(f"{API}/rates", params={"page_size": 1}, headers=h)).json()
    assert len(listed["items"]) == 1 and listed["has_more"] is True
    assert isinstance(listed["items"][0]["rate"], str)


@pytest.mark.parametrize(
    "patch",
    [
        {"rate": 16000.5},  # angka JSON (float) ditolak
        {"rate": 16000},  # bahkan integer: wajib string
        {"rate": "1e3"},
        {"rate": "abc"},
        {"rate": "-1"},
        {"rate": " 1"},
        {"rate": "0.00000000001"},  # > 10 desimal
        {"rate": "0"},  # lolos pola, ditolak service (invalid_rate)
        {"from_currency": "US"},
        {"to_currency": "ID1"},
        {"from_currency": "IDR"},  # dari = ke (invalid_rate)
        {"from_currency": "ZZZ"},  # tak dikenal (currency.unknown)
        {"rate_type": "spot"},
        {"source": "api"},
        {"rate_date": "bukan-tanggal"},
        {"extra": 1},
    ],
)
async def test_invalid_put_is_422(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    patch: dict[str, Any],
) -> None:
    h = await _hdr(app, client, admin_engine, world, [VIEW, CONF])
    body = {**_body(), "to_currency": "IDR", **patch}
    body = {**body, "from_currency": patch.get("from_currency", "USD")}
    r = await client.put(f"{API}/rates", json=body, headers=h)
    assert r.status_code == 422, r.text


async def test_lookup_direct_inverse_amount_and_missing(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, [VIEW, CONF])
    await client.put(f"{API}/rates", json=_body(rate="16000"), headers=h)
    url = f"{API}/rates/lookup"
    q = {"from": "usd", "to": "idr", "on_date": "2031-06-01"}
    direct = await client.get(url, params={**q, "amount": "10.5"}, headers=h)
    assert direct.status_code == 200, direct.text
    out = direct.json()
    assert out["rate"] == "16000.0000000000" and out["converted"] == "168000"
    assert out["amount"] == "10.5" and out["from_currency"] == "USD"

    inverse = await client.get(
        url, params={"from": "IDR", "to": "USD", "on_date": "2031-06-01"}, headers=h
    )
    assert inverse.json()["rate"] == "0.0000625000" and inverse.json()["converted"] is None
    same = await client.get(
        url, params={"from": "IDR", "to": "IDR", "on_date": "2031-06-01"}, headers=h
    )
    assert same.json()["rate"] == "1"

    early = await client.get(url, params={**q, "on_date": "2031-04-30"}, headers=h)
    assert (early.status_code, early.json()["code"]) == (422, "currency.rate_not_found")
    tax = await client.get(url, params={**q, "rate_type": "tax"}, headers=h)
    assert (tax.status_code, tax.json()["code"]) == (422, "currency.rate_not_found")
    for bad in (
        {**q, "from": "US"},
        {**q, "amount": "1e3"},
        {**q, "rate_type": "spot"},
        {"from": "USD", "to": "IDR"},
    ):
        assert (await client.get(url, params=bad, headers=h)).status_code == 422


async def test_company_scoped_rates_visible_only_in_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    admin = await _hdr(app, client, admin_engine, world, [VIEW, CONF])
    day = "2031-07-01"
    await client.put(f"{API}/rates", json=_body(day, "15000"), headers=admin)  # tenant-wide
    x = await client.put(
        f"{API}/rates", json=_body(day, "17000", company_id=str(world.company_x)), headers=admin
    )
    y = await client.put(
        f"{API}/rates", json=_body(day, "18000", company_id=str(world.company_y)), headers=admin
    )
    assert x.status_code == y.status_code == 200

    only_x = await _hdr(
        app, client, admin_engine, world, [VIEW, CONF], scopes=[ScopeSpec(world.company_x)]
    )
    ids = {r["id"] for r in (await client.get(f"{API}/rates", headers=only_x)).json()["items"]}
    assert x.json()["id"] in ids and y.json()["id"] not in ids

    q = {"from": "USD", "to": "IDR", "on_date": day}
    own = await client.get(
        f"{API}/rates/lookup", params={**q, "company_id": str(world.company_x)}, headers=only_x
    )
    assert own.json()["rate"] == "17000.0000000000"
    other = await client.get(
        f"{API}/rates/lookup", params={**q, "company_id": str(world.company_y)}, headers=only_x
    )
    assert other.status_code == 403
    # tanpa company: kurs tenant-wide
    base = await client.get(f"{API}/rates/lookup", params=q, headers=only_x)
    assert base.json()["rate"] == "15000.0000000000"
    # menulis kurs tenant-wide / company lain butuh scope yang cukup
    assert (
        await client.put(f"{API}/rates", json=_body(day, "1"), headers=only_x)
    ).status_code == 403
    deny = await client.put(
        f"{API}/rates", json=_body(day, "1", company_id=str(world.company_y)), headers=only_x
    )
    assert deny.status_code == 403


async def test_active_company_header(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    ax = await _hdr(
        app, client, admin_engine, world, [VIEW, CONF], **{"X-Company-Id": str(world.company_x)}
    )
    day = "2031-08-01"
    # company body ≠ company aktif → 422 bersih (bukan 409/500)
    mismatch = await client.put(
        f"{API}/rates", json=_body(day, "1", company_id=str(world.company_y)), headers=ax
    )
    assert (mismatch.status_code, mismatch.json()["code"]) == (422, "request.invalid")
    ok = await client.put(
        f"{API}/rates", json=_body(day, "17000", company_id=str(world.company_x)), headers=ax
    )
    assert ok.status_code == 200, ok.text
    q = {"from": "USD", "to": "IDR", "on_date": day}
    # tanpa company_id: memakai company aktif
    default = await client.get(f"{API}/rates/lookup", params=q, headers=ax)
    assert default.json()["company_id"] == str(world.company_x)
    assert default.json()["rate"] == "17000.0000000000"
    wrong = await client.get(
        f"{API}/rates/lookup", params={**q, "company_id": str(world.company_y)}, headers=ax
    )
    assert wrong.status_code == 422


async def test_list_rates_filters(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, [VIEW, CONF])
    ids: dict[str, str] = {}
    for key, body in {
        "usd_may": _body("2032-05-01", "16000"),
        "usd_jun": _body("2032-06-01", "16100"),
        "usd_tax": _body("2032-06-01", "16200", rate_type="tax"),
        "eur_jun": {**_body("2032-06-02", "17000"), "from_currency": "EUR"},
        "sgd_usd": {**_body("2032-06-03", "0.75"), "from_currency": "SGD", "to_currency": "USD"},
        "usd_x": _body("2032-06-01", "16300", company_id=str(world.company_x)),
    }.items():
        r = await client.put(f"{API}/rates", json=body, headers=h)
        assert r.status_code == 200, r.text
        ids[key] = r.json()["id"]

    async def listed(**params: str) -> list[str]:
        r = await client.get(
            f"{API}/rates", params={"date_from": "2032-01-01", **params}, headers=h
        )
        assert r.status_code == 200, r.text
        return [ids_by_value[i["id"]] for i in r.json()["items"] if i["id"] in ids_by_value]

    ids_by_value = {v: k for k, v in ids.items()}
    # urut tanggal menurun
    assert (await listed())[0] == "sgd_usd"
    assert set(await listed(**{"from": "usd"})) == {"usd_may", "usd_jun", "usd_tax", "usd_x"}
    assert set(await listed(to="USD")) == {"sgd_usd"}
    assert set(await listed(currency="usd")) == {
        "usd_may", "usd_jun", "usd_tax", "usd_x", "sgd_usd"
    }  # fmt: skip
    assert set(await listed(rate_type="tax")) == {"usd_tax"}
    assert set(await listed(level="company")) == {"usd_x"}
    assert "usd_x" not in await listed(level="tenant")
    assert set(await listed(company_id=str(world.company_x))) == {"usd_x"}
    assert (
        set(await listed(**{"from": "USD", "date_from": "2032-05-15", "date_to": "2032-05-31"}))
        == set()
    )
    assert set(await listed(**{"from": "USD", "date_to": "2032-05-31"})) == {"usd_may"}

    assert set(await listed(to="usd")) == {"sgd_usd"}
    # tanggal sama → id menurun; paginasi has_more
    same_day = await listed(**{"from": "USD", "date_from": "2032-06-01", "date_to": "2032-06-01"})
    assert same_day == sorted(same_day, key=lambda k: ids[k], reverse=True) and len(same_day) == 3
    params = {"from": "USD", "date_from": "2032-01-01", "page_size": "2"}
    p1 = (await client.get(f"{API}/rates", params=params, headers=h)).json()
    p2 = (await client.get(f"{API}/rates", params={**params, "page": "2"}, headers=h)).json()
    assert p1["has_more"] and not p2["has_more"]
    assert len(p1["items"]) == 2 and len(p2["items"]) == 2
    assert not {i["id"] for i in p1["items"]} & {i["id"] for i in p2["items"]}

    for bad in (
        {"page": "0"},
        {"page_size": "201"},
        {"rate_type": "spot"},
        {"from": "US"},
        {"currency": "1234"},
        {"level": "branch"},
        {"date_from": "2032-06-02", "date_to": "2032-06-01"},
        {"level": "tenant", "company_id": str(world.company_x)},
    ):
        r = await client.get(f"{API}/rates", params=bad, headers=h)
        assert r.status_code == 422, (bad, r.text)


async def test_list_rates_company_filter_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    only_x = await _hdr(
        app, client, admin_engine, world, [VIEW], scopes=[ScopeSpec(world.company_x)]
    )
    own = await client.get(
        f"{API}/rates", params={"company_id": str(world.company_x)}, headers=only_x
    )
    assert own.status_code == 200
    other = await client.get(
        f"{API}/rates", params={"company_id": str(world.company_y)}, headers=only_x
    )
    assert other.status_code == 403
    ax = await _hdr(
        app, client, admin_engine, world, [VIEW], **{"X-Company-Id": str(world.company_x)}
    )
    mismatch = await client.get(
        f"{API}/rates", params={"company_id": str(world.company_y)}, headers=ax
    )
    assert (mismatch.status_code, mismatch.json()["code"]) == (422, "request.invalid")
    same = await client.get(f"{API}/rates", params={"company_id": str(world.company_x)}, headers=ax)
    assert same.status_code == 200
