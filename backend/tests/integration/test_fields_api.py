# ruff: noqa: F811
"""API `/api/v1/fields/*`: pengaturan field kustom (#318, CORE-DYN-01, ADR 0014 §14).

Isolasi lintas-tenant per rute diuji harness (`tests/isolation/specs.py`); aturan definisi yang
murni di `test_custom_fields.py`.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.ids import uuid7
from app.framework.custom_fields.registry import customizable
from app.modules.iam.services import ScopeSpec
from app.modules.registry import module_registry
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables, define, new_tenant  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _code, _owner, factory  # noqa: F401
from tests.isolation.generated import enable_generated_modules

API = "/api/v1/fields"
VIEW, CONF = "core.fields.view", "core.fields.configure"
SEE_ORG = ["org.company.view", "org.branch.view"]
Headers = dict[str, str]
Join = Callable[..., Awaitable[tuple[Headers, UUID]]]


@pytest.fixture
async def owner(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory
) -> Headers:
    return await _owner(app, client, admin_engine, world)


@pytest.fixture
def join(app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World) -> Join:
    async def make(
        *perms: str, scopes: list[ScopeSpec] | None = None, **extra: str
    ) -> tuple[Headers, UUID]:
        user_id, email, _, role = await add_member(
            admin_engine, world.tenant_id, permissions=[*perms, *SEE_ORG],
            scope_all=scopes is None, scopes=scopes,
        )  # fmt: skip
        return await tenant_headers(app, client, user_id, email, world.tenant_id, **extra), role

    return make


def _body(key: str, model: str = "org.branch", **kw: Any) -> dict[str, Any]:
    label = {"id": f"Label {key}", "en": key}
    return {"model_key": model, "field_key": key, "field_type": "text", "label": label, **kw}


async def _create(client: httpx.AsyncClient, who: Headers, key: str, **kw: Any) -> dict[str, Any]:
    r = await client.post(f"{API}/definitions", headers=who, json=_body(key, **kw))
    assert r.status_code == 201, r.text
    assert r.headers["ETag"] == '"1"'
    return dict(r.json())


async def _patch(
    client: httpx.AsyncClient, who: Headers, row: dict[str, Any], **changes: Any
) -> httpx.Response:
    tag = {"If-Match": f'"{row["version"]}"'}
    return await client.patch(f"{API}/definitions/{row['id']}", headers=who | tag, json=changes)


async def _delete(client: httpx.AsyncClient, who: Headers, row: dict[str, Any]) -> httpx.Response:
    tag = {"If-Match": f'"{row["version"]}"'}
    return await client.delete(f"{API}/definitions/{row['id']}", headers=who | tag)


async def _keys(client: httpx.AsyncClient, who: Headers, **params: Any) -> list[str]:
    r = await client.get(f"{API}/definitions", headers=who, params=params)
    assert r.status_code == 200, r.text
    return [i["field_key"] for i in r.json()["items"]]


def test_every_customizable_model_has_a_view_permission() -> None:
    """Daftar jenis data disaring `<key>.view`: tanpa izin itu modelnya tak pernah bisa diatur."""
    from app.core.iam.registry import registry

    missing = [e.key for e in customizable.entries() if not registry.is_registered(f"{e.key}.view")]
    assert missing == []
    assert {e.key.partition(".")[0] for e in customizable.entries()} <= module_registry.keys()


async def test_an_admin_adds_a_field_and_fills_it_in(
    client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, owner: Headers, join: Join,
    att_tables: None,
) -> None:  # fmt: skip
    models = await client.get(f"{API}/models", headers=owner)
    assert "contacts.contact" not in {m["key"] for m in models.json()["items"]}  # belum aktif
    refused = await client.post(
        f"{API}/definitions", headers=owner, json=_body("npwp", "contacts.contact")
    )
    assert _code(refused) == (422, "custom_field.model_invalid")

    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)
    items = {m["key"]: m["has_company"] for m in (await client.get(f"{API}/models", headers=owner)).json()["items"]}  # fmt: skip # noqa: E501
    assert (items["contacts.contact"], items["org.company"]) == (True, False)
    options = [{"value": "gold", "label": {"id": "Emas"}}]
    field = await _create(
        client, owner, "tier", model="contacts.contact", field_type="choice",
        config={"options": options}, filterable=True, help_text={"id": "x" * 500},
    )  # fmt: skip
    assert (field["can_manage"], field["personal"], field["active"]) == (True, False, True)
    assert (await client.get(f"{API}/definitions/{field['id']}", headers=owner)).json() == field

    contacts = "/api/v1/contacts/contacts"
    body = {"company_id": str(world.company_x), "code": "C1", "name": "PT", "kind": "customer"}
    made = await client.post(
        contacts, headers=owner, json=body | {"custom_fields": {"tier": "gold"}}
    )
    assert made.status_code == 201, made.text
    await client.post(contacts, headers=owner, json=body | {"code": "C2"})
    usage = await client.get(f"{API}/definitions/{field['id']}/usage", headers=owner)
    assert usage.json() == {"count": 1, "capped": False, "flows": []}

    # Dihapus: hilang dari data, tetapi nilainya kembali bila key yang sama dibuat lagi.
    assert (await _delete(client, owner, field)).status_code == 204
    url = f"{contacts}/{made.json()['id']}"
    assert (await client.get(url, headers=owner)).json()["custom_fields"] == {}
    assert await _keys(client, owner) == []
    again = _body("tier", "contacts.contact")
    r = await client.post(f"{API}/definitions", headers=owner, json=again)
    assert _code(r) == (409, "custom_field.key_reserved")
    await _create(
        client, owner, "tier", model="contacts.contact", field_type="choice",
        config={"options": options},
    )  # fmt: skip
    assert (await client.get(url, headers=owner)).json()["custom_fields"] == {"tier": "gold"}


async def test_permissions_versions_and_bad_input(
    client: httpx.AsyncClient, owner: Headers, join: Join
) -> None:
    row = await _create(client, owner, "note")
    url = f"{API}/definitions/{row['id']}"
    viewer, _ = await join(VIEW)
    nobody, _ = await join()
    assert (await client.get(url, headers=viewer)).json()["can_manage"] is False
    for path in ("models", "definitions", f"definitions/{row['id']}", f"definitions/{row['id']}/usage"):  # fmt: skip # noqa: E501
        assert (await client.get(f"{API}/{path}", headers=nobody)).status_code == 403
    for refused in (
        await client.post(f"{API}/definitions", headers=viewer, json=_body("other")),
        await _patch(client, viewer, row, required=True),
        await _delete(client, viewer, row),
    ):
        assert _code(refused) == (403, "permission.denied")

    changed = await _patch(client, owner, row, required=True, personal=True, tab=" Pajak ")
    assert changed.status_code == 200, changed.text
    new = changed.json()
    assert (new["required"], new["personal"], new["tab"], new["version"]) == (True, True, "Pajak", 2)  # fmt: skip # noqa: E501
    assert _code(await _patch(client, owner, row, required=False)) == (409, "record.version_conflict")  # fmt: skip # noqa: E501
    assert _code(await _delete(client, owner, row)) == (409, "record.version_conflict")
    assert (await client.patch(url, headers=owner, json={})).status_code == 428

    bad: tuple[dict[str, Any], ...] = (
        {"label": {"id": "a\x00b"}},
        {"label": {"id": "x"}, "help_text": {"id": "\ud800"}},
        {"help_text": {"id": "x" * 501}},
        {"section": "a\x00"},
        {"field_key": "a\x00"},
        {"visible_role_ids": [str(uuid7())]},
        {"field_type": "choice", "config": {"options": []}},
        {"field_type": "relation", "config": {"target_model": "org.nope"}},
        {"field_type": "relation", "config": {"target_model": ["org.company"]}},
        {"visible_role_ids": [str(uuid7()) for _ in range(51)]},
        {"sort_order": 10**12},
        {"personal": None},
    )
    for change in bad:
        r = await client.post(
            f"{API}/definitions",
            headers=owner | {"Content-Type": "application/json"},
            content=json.dumps(_body("fresh") | change),
        )
        assert r.status_code == 422, (change, r.text)
    for change in ({"field_type": "integer"}, {"personal": None}, {"editable_role_ids": [str(uuid7())]}):  # fmt: skip # noqa: E501
        assert (await _patch(client, owner, new, **change)).status_code == 422
    assert await _keys(client, owner, model_key="org.branch", active=True) == ["note"]


async def test_company_scope_limits_who_defines_what(
    client: httpx.AsyncClient, world: World, owner: Headers, join: Join
) -> None:
    x, y = str(world.company_x), str(world.company_y)
    shared = await _create(client, owner, "shared")
    ours = await _create(client, owner, "ours", company_id=x)
    theirs = await _create(client, owner, "theirs", company_id=y)
    everything = await _keys(client, owner)
    assert (everything[0], set(everything[1:])) == ("shared", {"ours", "theirs"})
    assert await _keys(client, owner, company_id=x) == ["ours"]

    near, _ = await join(VIEW, CONF, scopes=[ScopeSpec(company_id=world.company_x)])
    assert await _keys(client, near) == ["shared", "ours"]
    listed = await client.get(f"{API}/definitions", headers=near)
    assert [i["can_manage"] for i in listed.json()["items"]] == [False, True]
    assert _code(await _patch(client, near, shared, required=True)) == (403, "scope.denied")
    assert _code(await _patch(client, near, theirs, required=True)) == (404, "record.not_found")
    tenant_wide = await client.post(f"{API}/definitions", headers=near, json=_body("wide"))
    assert _code(tenant_wide) == (403, "scope.denied")
    assert (await _patch(client, near, ours, required=True)).status_code == 200

    # Akses satu cabang tidak cukup untuk aturan yang berlaku di seluruh perusahaan.
    branch = ScopeSpec(company_id=world.company_x, branch_id=world.branch_a)
    narrow, _ = await join(VIEW, CONF, scopes=[branch])
    r = await client.post(f"{API}/definitions", headers=narrow, json=_body("deep", company_id=x))
    assert _code(r) == (403, "company.access_denied")
    assert (await _delete(client, narrow, ours | {"version": 2})).status_code == 403

    # Company aktif: definisi company lain tidak terlihat dan tidak bisa dibuat.
    async def may_add(who: Headers) -> tuple[bool, bool]:
        got = (await client.get(f"{API}/models", headers=who)).json()
        return got["can_create_shared"], got["can_create_company"]

    active = owner | {"X-Company-Id": x}
    assert (await may_add(owner), await may_add(active)) == ((True, False), (True, True))
    assert await may_add(near | {"X-Company-Id": x}) == (False, True)
    assert await may_add(narrow | {"X-Company-Id": x}) == (False, False)
    viewer, _ = await join(VIEW)
    assert await may_add(viewer | {"X-Company-Id": x}) == (False, False)
    assert await _keys(client, active) == ["shared", "ours"]
    r = await client.get(f"{API}/definitions/{theirs['id']}", headers=active)
    assert _code(r) == (404, "record.not_found")
    r = await client.post(f"{API}/definitions", headers=active, json=_body("deep", company_id=y))
    assert r.status_code == 422
    unknown = _body("deep", company_id=str(uuid7()))
    r = await client.post(f"{API}/definitions", headers=owner, json=unknown)
    assert _code(r) == (422, "record.reference_invalid")
    r = await client.post(
        f"{API}/definitions", headers=owner, json=_body("deep", "org.company", company_id=x)
    )
    assert _code(r) == (422, "custom_field.definition_invalid")


async def test_a_field_kept_from_a_role_cannot_be_opened_by_it(
    client: httpx.AsyncClient, world: World, owner: Headers, join: Join
) -> None:
    """Pengatur field tidak bisa menambahkan role-nya sendiri ke field yang disembunyikan darinya,
    langsung maupun lewat definisi lain dengan key yang sama."""
    admin, own_role = await join(VIEW, CONF)
    payroll, payroll_role = await join(VIEW, CONF)
    limits = {"visible_role_ids": [str(payroll_role)]}
    hidden = await _create(client, owner, "salary", **limits)
    fixed = await _create(client, owner, "grade", editable_role_ids=[str(payroll_role)])
    refused = (403, "custom_field.restricted")
    for row in (hidden, fixed):
        shown = await client.get(f"{API}/definitions/{row['id']}", headers=admin)
        assert shown.json()["can_manage"] is False
        for change in (
            {"visible_role_ids": None, "editable_role_ids": None},
            {"visible_role_ids": [str(own_role)]},
            {"active": False},
        ):
            assert _code(await _patch(client, admin, row, **change)) == refused
        assert _code(await _delete(client, admin, row)) == refused
    override = _body("salary", company_id=str(world.company_x))
    r = await client.post(f"{API}/definitions", headers=admin, json=override)
    assert _code(r) == refused
    assert (await _patch(client, payroll, hidden, sort_order=3)).status_code == 200
    assert (await _delete(client, owner, hidden | {"version": 2})).status_code == 204
    r = await client.post(f"{API}/definitions", headers=admin, json=_body("salary"))
    assert _code(r) == refused  # nilai lamanya akan muncul lagi
    # Juga bila perusahaan lain masih punya definisi terbuka dengan key itu.
    x, y = str(world.company_x), str(world.company_y)
    off = await _create(client, owner, "salary", company_id=y, active=False)
    r = await client.post(f"{API}/definitions", headers=admin, json=_body("salary"))
    assert _code(r) == refused
    assert _code(await _patch(client, admin, off, active=True)) == refused
    assert (await _patch(client, admin, off, sort_order=1)).status_code == 200
    usage = await client.get(f"{API}/definitions/{fixed['id']}/usage", headers=admin)
    assert _code(usage) == refused
    # Definisi tenant terbuka, tetapi satu perusahaan membatasinya: jumlahnya ikut tertutup.
    level = await _create(client, owner, "level")
    await _create(client, owner, "level", company_id=x, **limits)
    usage = await client.get(f"{API}/definitions/{level['id']}/usage", headers=admin)
    assert _code(usage) == refused
    r = await client.post(f"{API}/definitions", headers=admin, json=_body("salary", company_id=x))
    assert _code(r) == refused
    assert (await client.post(f"{API}/definitions", headers=payroll, json=_body("salary"))).status_code == 201  # fmt: skip # noqa: E501


async def test_a_change_waiting_for_another_one_uses_its_result(
    client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, owner: Headers, join: Join
) -> None:
    """Field dibatasi Owner sementara admin menyimpan: admin tidak boleh menulis batas lamanya."""
    admin, _ = await join(VIEW, CONF)
    row = await _create(client, owner, "bonus")
    lock = "SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"
    key = {"k": f"custom_field_definitions:{world.tenant_id}:org.branch"}
    sql = "UPDATE custom_field_definitions SET visible_role_ids = '{}', version = 2 WHERE id = :i"
    async with admin_engine.begin() as conn:
        await conn.execute(text(lock), key)
        await conn.execute(text(sql), {"i": row["id"]})
        after = row | {"version": 2}
        waiting = [
            asyncio.create_task(_patch(client, admin, after, sort_order=5)),
            asyncio.create_task(_delete(client, admin, after)),
        ]
        await asyncio.sleep(0.5)
        assert not any(w.done() for w in waiting)
    assert [_code(r) for r in await asyncio.gather(*waiting)] == [(403, "custom_field.restricted")] * 2  # fmt: skip # noqa: E501
    kept = await client.get(f"{API}/definitions/{row['id']}", headers=owner)
    assert (kept.json()["visible_role_ids"], kept.json()["version"]) == ([], 2)


async def test_personal_values_in_an_approval_condition(
    client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, owner: Headers,
    att_tables: None,
) -> None:  # fmt: skip
    """Nilai yang dipakai syarat alur disalin ke pengajuan; salinannya tidak boleh bocor juga."""
    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)
    await _create(client, owner, "nik", model="contacts.contact", personal=True)
    flows = "/api/v1/approval"

    async def post(url: str, ok: int = 201, **json: Any) -> dict[str, Any]:
        r = await client.post(url, headers=owner, json=json)
        assert r.status_code == ok, r.text
        return dict(r.json())

    flow = await post(f"{flows}/flows", document_type="contacts.contact", name="Kontak")
    version = await post(f"{flows}/flows/{flow['id']}/versions")
    condition = {"field": "custom.nik", "op": "eq", "value": "3173-9"}
    route = await post(
        f"{flows}/versions/{version['id']}/routes", name="Khusus", priority=1, condition=condition
    )
    _, _, _, role = await add_member(admin_engine, world.tenant_id, permissions=[])
    level = {"level_no": 1, "name": "Atasan", "approver_type": "role", "role_id": str(role)}
    other = await post(f"{flows}/versions/{version['id']}/routes", name="Umum", priority=2)
    for each in (route, other):
        await post(f"{flows}/routes/{each['id']}/levels", **level)
    await post(f"{flows}/versions/{version['id']}/publish", ok=200)
    contact = {"company_id": str(world.company_x), "code": "C1", "name": "PT", "kind": "customer"}
    made = await post("/api/v1/contacts/contacts", **contact, custom_fields={"nik": "3173-9"})
    sent = await client.post(
        f"/api/v1/contacts/contacts/{made['id']}/submit", headers=owner | {"If-Match": '"1"'}
    )
    assert sent.json()["approval_status"] == "pending", sent.text
    params = {"document_type": "contacts.contact", "document_id": made["id"]}
    history = await client.get(f"{flows}/history", headers=owner, params=params)
    assert history.status_code == 200, history.text
    assert "3173-9" not in history.text
    async with admin_engine.connect() as conn:
        logged = await conn.scalar(
            text(
                "SELECT string_agg(changes::text || coalesce(details::text, ''), '|') "
                "FROM audit_log WHERE tenant_id = :t AND entity_type IN "
                "('approval_requests', 'contacts')"
            ),
            {"t": world.tenant_id},
        )
    assert "flow_version_id" in logged
    assert "3173-9" not in logged


async def test_personal_values_stay_out_of_the_audit_log(
    client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, owner: Headers
) -> None:
    async def trail(record: str) -> str:
        sql = (
            "SELECT string_agg(changes::text, '|' ORDER BY id) FROM audit_log WHERE entity_id = :i"
        )
        async with admin_engine.connect() as conn:
            return str(await conn.scalar(text(sql), {"i": record}))

    branches = "/api/v1/org/branches"

    async def write(record: str, version: int, **cf: Any) -> None:
        r = await client.patch(
            f"{branches}/{record}", headers=owner | {"If-Match": f'"{version}"'},
            json={"custom_fields": cf},
        )  # fmt: skip
        assert r.status_code == 200, r.text

    await _create(client, owner, "size")
    nik = await _create(client, owner, "nik")
    # Ditandai di satu perusahaan saja: berlaku untuk key itu di semua perusahaan.
    override = await _create(client, owner, "nik", company_id=str(world.company_y), personal=True)
    body = {"company_id": str(world.company_x), "code": "B9", "name": "Cabang"}
    made = await client.post(
        branches, headers=owner, json=body | {"custom_fields": {"nik": "3173-1", "size": "S"}}
    )
    assert made.status_code == 201, made.text
    record = made.json()["id"]
    await write(record, 1, nik="3173-2")
    assert (await _delete(client, owner, override)).status_code == 204
    await write(record, 2, nik="3173-3", size="M")  # definisi yang terhapus tetap menyamarkan
    seen = await trail(record)
    assert "3173" not in seen
    assert seen.count('"nik": "[redacted]"') == 5  # buat, lalu lama dan baru dua kali
    assert '"size": "M"' in seen
    marked = await _patch(client, owner, nik, personal=True)
    assert marked.status_code == 200
    undo = await _patch(client, owner, marked.json(), personal=False)
    assert _code(undo) == (422, "custom_field.definition_invalid")  # tandanya satu arah
    # Nilainya sendiri tetap ada bagi yang berhak melihat datanya.
    values = (await client.get(f"{branches}/{record}", headers=owner)).json()["custom_fields"]
    assert values == {"nik": "3173-3", "size": "M"}
    assert nik["personal"] is False


async def test_a_role_deleted_meanwhile_cannot_limit_a_field(
    client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, owner: Headers
) -> None:
    made = await client.post("/api/v1/iam/roles", headers=owner, json={"name": "Sementara", "permissions": []})  # fmt: skip # noqa: E501
    assert made.status_code == 201, made.text
    role = made.json()["id"]
    async with admin_engine.begin() as conn:  # penghapusan role yang sedang berjalan
        await conn.execute(text("SELECT 1 FROM iam_roles WHERE id = :i FOR UPDATE"), {"i": role})
        await conn.execute(
            text("UPDATE iam_roles SET deleted_at = now() WHERE id = :i"), {"i": role}
        )
        body = _body("late", visible_role_ids=[role])
        waiting = asyncio.create_task(client.post(f"{API}/definitions", headers=owner, json=body))
        await asyncio.sleep(0.4)
        assert not waiting.done()
    assert _code(await waiting) == (422, "custom_field.definition_invalid")
