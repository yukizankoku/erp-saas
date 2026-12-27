# ruff: noqa: F811
"""API org: nilai & filter field kustom, label referensi cabang (#231, ADR 0014, ADR 0019)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.iam.services import ScopeSpec
from app.modules.org.schemas import CompanyRead
from app.modules.org.services import BranchService
from tests.integration.iam_helpers import World, add_member, build_world, tenant_headers
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import (  # noqa: F401
    ADMIN,
    BranchCreate,
    cf_tables,
    define,
    scope,
    write_company,
)
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/org"
VIEW = ["org.company.view", "org.branch.view", "org.warehouse.view"]


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None, cf_tables: None) -> Factory:
    return session_factory


async def _member(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World,
    perms: list[str] | None = None, scopes: list[ScopeSpec] | None = None,
) -> dict[str, str]:  # fmt: skip
    user_id, email, *_ = await add_member(
        admin, world.tenant_id, permissions=perms or VIEW, scope_all=scopes is None, scopes=scopes
    )
    return await tenant_headers(app, client, user_id, email, world.tenant_id)


async def _owner(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World
) -> dict[str, str]:
    async with admin.connect() as conn:
        email = await conn.scalar(
            text("SELECT email FROM users WHERE id = :u"), {"u": world.owner_id}
        )
    return await tenant_headers(app, client, world.owner_id, str(email), world.tenant_id)


async def _branch(factory: Factory, world: World, company: UUID, code: str, **cf: Any) -> UUID:
    async with scope(factory, world.tenant_id) as s:
        data = BranchCreate(company_id=company, code=code, name=f"Cabang {code}", custom_fields=cf)
        return (await BranchService(s).create(data, access=ADMIN)).id


def _ids(r: httpx.Response) -> set[str]:
    assert r.status_code == 200, r.text
    return {i["id"] for i in r.json()["items"]}


def _code(r: httpx.Response) -> tuple[int, str]:
    return r.status_code, str(r.json()["code"])


def test_read_schema_never_picks_up_raw_orm_values() -> None:
    """Jalur yang lupa memanggil `read_custom_fields` mengembalikan `{}`, bukan nilai mentah."""
    field = CompanyRead.model_fields["custom_fields"]
    assert field.validation_alias == "visible_custom_fields"


async def test_read_returns_only_fields_visible_to_the_caller(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    t, company = world.tenant_id, world.company_x
    await define(factory, t, "note")
    await define(factory, t, "secret", visible_role_ids=[])
    await write_company(factory, t, company, {"note": "halo", "secret": "rahasia"})
    member = await _member(app, client, admin_engine, world, [*VIEW, "org.company.edit"])
    owner = await _owner(app, client, admin_engine, world)
    url = f"{API}/companies/{company}"

    one = await client.get(url, headers=member)
    assert one.json()["custom_fields"] == {"note": "halo"}
    page = (await client.get(f"{API}/companies", headers=member)).json()["items"]
    by_id = {i["id"]: i["custom_fields"] for i in page}
    assert by_id[str(company)] == {"note": "halo"} and by_id[str(world.company_y)] == {}
    patched = await client.patch(
        url,
        json={"legal_name": "PT Ganti"},
        headers={**member, "If-Match": str(one.json()["version"])},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["custom_fields"] == {"note": "halo"} and "rahasia" not in patched.text
    # PATCH tanpa `custom_fields` tidak menghapus nilai yang tersembunyi.
    full = await client.get(url, headers=owner)
    assert full.json()["custom_fields"] == {"note": "halo", "secret": "rahasia"}


async def test_relation_to_an_invisible_target_is_null(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    t = world.tenant_id
    await define(
        factory, t, "pair", "relation", config={"target_model": "org.branch"}, filterable=True
    )
    await write_company(factory, t, world.company_x, {"pair": str(world.branch_b)})
    url = f"{API}/companies/{world.company_x}"
    owner = await _owner(app, client, admin_engine, world)
    assert (await client.get(url, headers=owner)).json()["custom_fields"] == {
        "pair": str(world.branch_b)
    }
    only_a = await _member(
        app, client, admin_engine, world,
        scopes=[ScopeSpec(world.company_x, world.branch_a)],
    )  # fmt: skip
    r = await client.get(url, headers=only_a)
    assert r.status_code == 200 and r.json()["custom_fields"] == {"pair": None}
    # Filter tidak boleh membocorkan target yang disembunyikan saat dibaca.
    both = f"{world.branch_a},{world.branch_b}"
    for op, value in (("eq", str(world.branch_b)), ("in", both)):
        params = {f"filter[cf.pair][{op}]": value}
        hidden = await client.get(f"{API}/companies", params=params, headers=only_a)
        assert _ids(hidden) == set() and hidden.json()["total"] == 0
        seen = await client.get(f"{API}/companies", params=params, headers=owner)
        assert _ids(seen) == {str(world.company_x)}


async def test_filter_by_custom_field_types_and_errors(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    t, x = world.tenant_id, world.company_x
    mk: dict[str, Any] = {"model_key": "org.branch", "filterable": True}
    options = {"options": [{"value": v, "label": {"id": v}} for v in ("a", "b")]}
    await define(factory, t, "zone", "text", **mk)
    await define(factory, t, "size", "integer", **mk)
    await define(factory, t, "open", "boolean", **mk)
    await define(factory, t, "tags", "multi_choice", config=options, **mk)
    await define(factory, t, "rent", "money", config={"currency": "IDR"}, **mk)
    await define(factory, t, "at", "datetime", **mk)
    await define(factory, t, "closed", "text", model_key="org.branch")
    await define(factory, t, "hidden", "text", visible_role_ids=[], **mk)
    b1 = await _branch(
        factory, world, x, "F1",
        zone="utara", size=5, open=True, tags=["a"], rent={"amount": "10"}, hidden="z",
    )  # fmt: skip
    b2 = await _branch(factory, world, x, "F2", zone="selatan", size=7, open=False, tags=["a", "b"])
    h = await _member(app, client, admin_engine, world)

    async def get(**filters: str) -> httpx.Response:
        params = {f"filter[cf.{k}]": v for k, v in filters.items()}
        params = {k.replace("__", "][").replace("]]", "]"): v for k, v in params.items()}
        return await client.get(f"{API}/branches", params=params, headers=h)

    assert _ids(await get(zone__eq="utara")) == {str(b1)}
    assert _ids(await get(zone__in="utara,selatan")) == {str(b1), str(b2)}
    assert _ids(await get(size__eq="7")) == {str(b2)}
    assert _ids(await get(open__eq="true")) == {str(b1)}
    assert _ids(await get(tags__contains="b")) == {str(b2)}
    assert _ids(await get(rent__eq="10")) == {str(b1)}
    assert _ids(await get(zone__eq="utara", size__eq="7")) == set()  # digabung AND
    assert _ids(await get(rent__eq="9" * 30)) == set()  # 30 digit sah, di atas presisi bawaan
    for edge in ("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"):
        assert _code(await get(at__eq=edge)) == (422, "custom_field.invalid")
    # Digabung dengan pencarian biasa dan `total` ikut terfilter.
    mixed = await client.get(
        f"{API}/branches",
        params={"filter[cf.tags][contains]": "a", "q": "F2"},
        headers=h,
    )
    assert _ids(mixed) == {str(b2)} and mixed.json()["total"] == 1

    # Tak dikenal, tersembunyi, tidak filterable, operator salah: jawaban sama.
    bodies = [
        await get(nope__eq="z"),
        await get(hidden__eq="z"),
        await get(closed__eq="z"),
        await get(zone__ne="z"),
        await get(tags__eq="a"),
    ]
    assert {_code(r) for r in bodies} == {(422, "custom_field.not_filterable")}
    assert len({r.text for r in bodies}) == 1
    for bad in (await get(size__eq="x"), await get(open__eq="1"), await get(size__eq="9" * 19)):
        assert _code(bad) == (422, "custom_field.invalid")
    for path in ("branches", "warehouses", "companies"):  # key mentah ber-NUL: bukan 500
        r = await client.get(f"{API}/{path}?filter[cf.a%00b][eq]=x", headers=h)
        assert _code(r) == (422, "custom_field.not_filterable")
    for raw in ("", "a\x00b", "x" * 2001):
        assert (await get(zone__eq=raw)).status_code == 422
    # Pemanggil tanpa izin view tetap 403 sebelum filter diperiksa.
    none = await _member(app, client, admin_engine, world, ["org.company.view"])
    r = await client.get(f"{API}/branches?filter[cf.zone][eq]=utara", headers=none)
    assert r.status_code == 403


async def test_filter_uses_definitions_of_the_selected_company(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    """Override company Y menutup filter: hanya boleh bila daftar dibatasi ke company X."""
    t, x, y = world.tenant_id, world.company_x, world.company_y
    mk = {"model_key": "org.branch"}
    await define(factory, t, "zone", "text", **mk, filterable=True)
    b1 = await _branch(factory, world, x, "F1", zone="utara")
    await _branch(factory, world, y, "F2", zone="utara")
    await define(factory, t, "zone", "text", **mk, company_id=y, filterable=False)
    h = await _member(app, client, admin_engine, world)
    url, params = f"{API}/branches", {"filter[cf.zone][eq]": "utara"}

    assert _code(await client.get(url, params=params, headers=h))[1] == (
        "custom_field.not_filterable"
    )
    by_query = await client.get(url, params={**params, "company_id": str(x)}, headers=h)
    by_header = await client.get(url, params=params, headers={**h, "X-Company-Id": str(x)})
    assert _ids(by_query) == _ids(by_header) == {str(b1)}
    denied = await client.get(url, params={**params, "company_id": str(y)}, headers=h)
    assert _code(denied) == (422, "custom_field.not_filterable")


async def test_filters_and_values_do_not_cross_tenants(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    other = await build_world(admin_engine)
    for w in (world, other):
        await define(factory, w.tenant_id, "note", filterable=True)
        await write_company(factory, w.tenant_id, w.company_x, {"note": "sama"})
    await define(factory, other.tenant_id, "theirs", filterable=True)
    h = await _member(app, client, admin_engine, world)
    r = await client.get(f"{API}/companies", params={"filter[cf.note][eq]": "sama"}, headers=h)
    assert _ids(r) == {str(world.company_x)}
    r = await client.get(f"{API}/companies", params={"filter[cf.theirs][eq]": "x"}, headers=h)
    assert _code(r) == (422, "custom_field.not_filterable")


EDIT = [
    *VIEW,
    *(f"org.{m}.{a}" for m in ("company", "branch", "warehouse") for a in ("create", "edit")),
]


async def _patch(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], cf: Any, **body: Any
) -> httpx.Response:
    """PATCH pada versi terkini."""
    version = (await client.get(url, headers=headers)).json()["version"]
    payload = {**body, "custom_fields": cf}
    return await client.patch(url, json=payload, headers={**headers, "If-Match": str(version)})


def _issues(r: httpx.Response) -> dict[str, str]:
    assert _code(r) == (422, "custom_field.invalid"), r.text
    assert all(e["loc"][0] == "custom_fields" for e in r.json()["errors"])
    return {e["loc"][-1]: e["code"] for e in r.json()["errors"]}


async def test_write_values_on_create_and_patch_for_every_model(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    t, x = world.tenant_id, str(world.company_x)
    bodies = {
        "companies": ("org.company", {"code": "CF1", "legal_name": "PT CF"}),
        "branches": ("org.branch", {"code": "CF1", "name": "CF", "company_id": x}),
        "warehouses": ("org.warehouse", {"code": "CF1", "name": "CF", "company_id": x}),
    }
    for model, _ in bodies.values():
        await define(factory, t, "note", model_key=model)
        await define(factory, t, "rent", "money", model_key=model, config={"currency": "IDR"})
        await define(factory, t, "level", "integer", model_key=model, default_value=1)
    h = await _member(app, client, admin_engine, world, EDIT)
    for path, (_, body) in bodies.items():
        sent = {"note": " halo ", "rent": {"amount": "1500"}}
        made = await client.post(f"{API}/{path}", json={**body, "custom_fields": sent}, headers=h)
        assert made.status_code == 201, made.text
        rent = {"amount": "1500.00", "currency": "IDR"}
        assert made.json()["custom_fields"] == {"level": 1, "note": "halo", "rent": rent}
        # Key yang tidak dikirim tidak berubah; `null` mengosongkan.
        url = f"{API}/{path}/{made.json()['id']}"
        done = await _patch(client, url, h, {"note": None, "level": 3})
        assert done.status_code == 200, done.text
        assert done.json()["custom_fields"] == {"level": 3, "rent": rent}
        assert done.json()["version"] == made.json()["version"] + 1
        assert (await client.get(url, headers=h)).json()["custom_fields"] == {
            "level": 3,
            "rent": rent,
        }


async def test_write_rejects_unknown_hidden_and_readonly_alike(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    t = world.tenant_id
    other = await build_world(admin_engine)
    await define(factory, other.tenant_id, "theirs")
    await define(factory, t, "note")
    await define(factory, t, "hidden", visible_role_ids=[])
    await define(factory, t, "locked", editable_role_ids=[])
    await write_company(factory, t, world.company_x, {"note": "a", "hidden": "h", "locked": "l"})
    h = await _member(app, client, admin_engine, world, EDIT)
    owner = await _owner(app, client, admin_engine, world)
    url = f"{API}/companies/{world.company_x}"
    bad = ("nope", "hidden", "locked", "theirs")
    r = await _patch(client, url, h, {**dict.fromkeys(bad, "z"), "note": "b"})
    assert _issues(r) == dict.fromkeys(bad, "unknown")
    assert len({e["msg"] for e in r.json()["errors"]}) == 1
    # Mengosongkan juga ditolak, dan tidak ada yang tersimpan sebagian.
    assert _issues(await _patch(client, url, h, {"hidden": None})) == {"hidden": "unknown"}
    stored = (await client.get(url, headers=owner)).json()["custom_fields"]
    assert stored == {"note": "a", "hidden": "h", "locked": "l"}
    # Tulisan yang sah tidak menyentuh nilai yang tak terlihat/tak dapat diubah pemanggil.
    assert (await _patch(client, url, h, {"note": "b"})).status_code == 200
    stored = (await client.get(url, headers=owner)).json()["custom_fields"]
    assert stored == {"note": "b", "hidden": "h", "locked": "l"}


async def test_malformed_values_are_422_not_500(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    await define(factory, world.tenant_id, "note", config={"max_length": 4000})
    await define(factory, world.tenant_id, "size", "decimal")
    h = await _member(app, client, admin_engine, world, EDIT)
    url = f"{API}/companies/{world.company_x}"
    for value in ("a\x00b", 5, ["a"], {"a": 1}):
        assert _issues(await _patch(client, url, h, {"note": value})) == {"note": "type"}
    for value in (1.5, True, "1e999999999", "NaN"):
        assert _issues(await _patch(client, url, h, {"size": value})) == {"size": "type"}
    assert _issues(await _patch(client, url, h, {f"k{i}": 1 for i in range(101)})) == {
        "custom_fields": "too_large"
    }
    for cf in (None, [], "x", {"a\x00b": 1}, {"": 1}, {"k" * 65: 1}):
        r = await _patch(client, url, h, cf)
        assert _code(r) == (422, "request.invalid"), r.text
    # Surrogate tak berpasangan hanya bisa dikirim sebagai escape JSON mentah.
    version = (await client.get(url, headers=h)).json()["version"]
    raw = {**h, "If-Match": str(version), "Content-Type": "application/json"}
    for body in (r'{"custom_fields":{"note":"\ud800"}}', r'{"custom_fields":{"\ud800":1}}'):
        r = await client.patch(url, content=body, headers=raw)
        assert r.status_code == 422, r.text
    assert (await client.get(url, headers=h)).json()["custom_fields"] == {}


async def test_required_field_is_enforced_on_every_write(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    """ADR 0014 §5: berlaku juga untuk PATCH yang tidak menyentuh field kustom (record lama)."""
    t = world.tenant_id
    await define(factory, t, "region", model_key="org.branch", required=True)
    h = await _member(app, client, admin_engine, world, EDIT)
    url = f"{API}/branches/{world.branch_a}"
    version = (await client.get(url, headers=h)).json()["version"]
    name = {"name": "Baru"}
    r = await client.patch(url, json=name, headers={**h, "If-Match": str(version)})
    assert _issues(r) == {"region": "required"}
    body = {"company_id": str(world.company_x), "code": "R1", "name": "R"}
    assert _issues(await client.post(f"{API}/branches", json=body, headers=h)) == {
        "region": "required"
    }
    # Versi basi → 409 lebih dulu: klien memuat ulang sebelum memperbaiki isian.
    stale = await client.patch(url, json=name, headers={**h, "If-Match": str(version + 1)})
    assert _code(stale) == (409, "record.version_conflict")
    done = await _patch(client, url, h, {"region": "utara"}, **name)
    assert done.status_code == 200 and done.json()["name"] == "Baru"
    # Field wajib yang tidak dapat diisi pemanggil tidak memblokirnya.
    await define(factory, t, "audit", model_key="org.branch", required=True, editable_role_ids=[])
    assert (await _patch(client, url, h, {}, name="Lagi")).status_code == 200


async def test_write_scope_is_checked_before_field_values(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    """Di luar scope tulis → 403/404, bukan 422 berisi aturan field."""
    for model in ("org.company", "org.branch", "org.warehouse"):
        await define(factory, world.tenant_id, "note", model_key=model, required=True)
    h = await _member(
        app, client, admin_engine, world, EDIT, [ScopeSpec(world.company_x, world.branch_a)]
    )
    r = await _patch(client, f"{API}/companies/{world.company_x}", h, {"nope": 1})
    assert _code(r) == (403, "scope.denied"), r.text
    for path in (f"branches/{world.branch_b}", f"warehouses/{world.wh_x}"):
        r = await client.patch(
            f"{API}/{path}", json={"custom_fields": {"nope": 1}}, headers={**h, "If-Match": "1"}
        )
        assert _code(r) == (404, "record.not_found"), (path, r.text)
    ok = await _patch(client, f"{API}/warehouses/{world.wh_a}", h, {"note": "x"})
    assert ok.status_code == 200, ok.text
    # Terlihat tetapi tak boleh ditulis (scope gudang saja), dan membuat company tanpa scope semua:
    # `note` wajib tidak boleh bocor sebagai 422.
    only = [ScopeSpec(world.company_x, None, world.wh_a), ScopeSpec(world.company_y)]
    h = await _member(app, client, admin_engine, world, [*EDIT, "org.company.create"], only)
    assert (await client.get(f"{API}/warehouses/{world.wh_a}", headers=h)).status_code == 200
    r = await _patch(client, f"{API}/warehouses/{world.wh_a}", h, {"nope": 1})
    assert _code(r) == (403, "scope.denied"), r.text
    r = await client.post(f"{API}/companies", headers=h, json={"code": "N1", "legal_name": "N"})
    assert _code(r) == (403, "scope.denied"), r.text


async def test_warehouse_carries_branch_label_without_branch_view(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    async with scope(factory, world.tenant_id) as s:
        branch = await BranchService(s).get(world.branch_a)
        name = branch.name
    h = await _member(app, client, admin_engine, world, ["org.warehouse.view"])
    assert (await client.get(f"{API}/branches", headers=h)).status_code == 403
    items = (await client.get(f"{API}/warehouses", headers=h)).json()["items"]
    labels = {i["id"]: i["branch_id_label"] for i in items}
    assert labels[str(world.wh_a)] == name and labels[str(world.wh_x)] is None
    one = await client.get(f"{API}/warehouses/{world.wh_a}", headers=h)
    assert one.json()["branch_id_label"] == name


@asynccontextmanager
async def _count(factory: Factory, needle: str) -> AsyncIterator[list[str]]:
    seen: list[str] = []
    engine = factory.kw["bind"].sync_engine

    def record(conn: Any, cur: Any, statement: str, *a: Any) -> None:
        if needle in statement:
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_page_loads_definitions_once_for_many_companies(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> None:
    t = world.tenant_id
    await define(factory, t, "zone", "text", model_key="org.branch")
    await _branch(factory, world, world.company_x, "F1", zone="a")
    await _branch(factory, world, world.company_y, "F2", zone="b")
    h = await _member(app, client, admin_engine, world)
    async with _count(factory, "FROM custom_field_definitions") as seen:
        r = await client.get(f"{API}/branches", headers=h)
    values = [i["custom_fields"] for i in r.json()["items"] if i["custom_fields"]]
    assert sorted(v["zone"] for v in values) == ["a", "b"]
    assert len(seen) == 1
