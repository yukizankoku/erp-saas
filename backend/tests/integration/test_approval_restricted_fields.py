# ruff: noqa: F811
"""Field kustom di syarat alur persetujuan (#330, ADR 0014 §14, ADR 0018 §2-3).

Syarat pada field yang dibatasi role hanya boleh dibuat oleh yang boleh melihatnya, dan nilainya
tidak disalin ke pengajuan (tidak pernah di-purge).
"""

from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables, define  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _code, _owner, factory  # noqa: F401
from tests.isolation.generated import enable_generated_modules

API = "/api/v1/approval"
CONTACTS = "/api/v1/contacts/contacts"
MANAGER = [
    "core.approval.view", "core.approval.configure", "contacts.contact.view",
]  # fmt: skip


@pytest.fixture
async def ready(admin_engine: AsyncEngine, app: Any, world: World, att_tables: None) -> None:
    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)


class Flow:
    """Satu alur Kontak beserta draf kerjanya."""

    def __init__(self, client: httpx.AsyncClient, role: UUID) -> None:
        self.client, self.role, self.id = client, role, ""

    async def post(self, who: dict[str, str], url: str, **json: Any) -> httpx.Response:
        return await self.client.post(f"{API}{url}", headers=who, json=json)

    async def draft(self, who: dict[str, str]) -> dict[str, Any]:
        r = await self.post(who, f"/flows/{self.id}/versions")
        assert r.status_code == 201, r.text
        return r.json()  # type: ignore[no-any-return]

    async def route(
        self, who: dict[str, str], version: str, priority: int, key: str | None, value: str = "7"
    ) -> httpx.Response:
        cond = None if key is None else {"field": f"custom.{key}", "op": "eq", "value": value}
        made = await self.post(
            who, f"/versions/{version}/routes",
            name=f"R{priority}", priority=priority, condition={"not": cond} if cond else None,
        )  # fmt: skip
        if made.status_code == 201:
            level = {"level_no": 1, "name": "L", "approver_type": "role", "role_id": str(self.role)}
            r = await self.post(who, f"/routes/{made.json()['id']}/levels", **level)
            assert r.status_code == 201, r.text
        return made


@pytest.fixture
async def flow(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None
) -> Flow:
    *_, role = await add_member(admin_engine, world.tenant_id, permissions=MANAGER, scope_all=True)
    assert role is not None
    return Flow(client, role)


async def test_condition_on_a_restricted_field_needs_a_role_that_sees_it(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, flow: Flow,
) -> None:  # fmt: skip
    async def manager() -> tuple[dict[str, str], UUID]:
        user, email, _, role = await add_member(
            admin_engine, world.tenant_id, permissions=MANAGER, scope_all=True
        )
        assert role is not None
        return await tenant_headers(app, client, user, email, world.tenant_id), role

    owner = await _owner(app, client, admin_engine, world)
    outsider, _ = await manager()
    insider, role = await manager()
    model = {"model_key": "contacts.contact"}
    await define(factory, world.tenant_id, "salary", visible_role_ids=[role], **model)
    await define(factory, world.tenant_id, "region", **model)
    # Dibatasi hanya di satu company: alur tenant tetap berlaku untuk dokumennya.
    await define(factory, world.tenant_id, "grade", **model)
    await define(
        factory, world.tenant_id, "grade",
        company_id=world.company_y, visible_role_ids=[role], **model,
    )  # fmt: skip

    made = await flow.post(outsider, "/flows", document_type="contacts.contact", name="Kontak")
    flow.id = made.json()["id"]
    draft = (await flow.draft(outsider))["id"]
    for key in ("salary", "grade"):
        r = await flow.route(outsider, draft, 1, key)
        assert _code(r) == (422, "approval.condition_restricted"), key
    assert (await flow.route(outsider, draft, 1, "region")).status_code == 201
    assert (await flow.route(outsider, draft, 9, None)).status_code == 201
    assert (await flow.route(insider, draft, 2, "salary")).status_code == 201
    assert (await flow.route(owner, draft, 3, "grade")).status_code == 201

    # Menerbitkan syarat baru orang lain juga ditolak; pemegang role-nya boleh.
    r = await flow.post(outsider, f"/versions/{draft}/publish")
    assert _code(r) == (422, "approval.condition_restricted")
    r = await flow.post(owner, f"/versions/{draft}/publish")
    assert r.status_code == 200, r.text

    # Draf berikutnya menyalin syarat itu: boleh dipertahankan dan diterbitkan, tidak boleh diubah.
    copy = await flow.draft(outsider)
    salary = next(x for x in copy["routes"] if "salary" in str(x["condition"]))
    region = next(x for x in copy["routes"] if "region" in str(x["condition"]))

    async def patch(row: dict[str, Any], **json: Any) -> httpx.Response:
        head = outsider | {"If-Match": f'"{row["version"]}"'}
        return await client.patch(f"{API}/routes/{row['id']}", headers=head, json=json)

    probe = {"field": "custom.salary", "op": "gt", "value": "10"}
    for row in (salary, region):
        assert _code(await patch(row, condition=probe)) == (422, "approval.condition_restricted")
    kept = await patch(salary, name="Gaji", condition=salary["condition"])
    assert (kept.status_code, kept.json()["name"]) == (200, "Gaji")
    r = await flow.post(outsider, f"/versions/{copy['id']}/publish")
    assert r.status_code == 200, r.text


async def test_deleted_definitions_still_hide_their_values(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, flow: Flow,
) -> None:  # fmt: skip
    """Nilai field yang definisinya dihapus masih ada di record, jadi masih bisa ditebak."""
    user, email, *_ = await add_member(
        admin_engine, world.tenant_id, permissions=MANAGER, scope_all=True
    )
    manager = await tenant_headers(app, client, user, email, world.tenant_id)
    gone = await define(
        factory, world.tenant_id, "salary",
        model_key="contacts.contact", visible_role_ids=[flow.role],
    )  # fmt: skip
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE custom_field_definitions SET deleted_at = now() WHERE id = :i"),
            {"i": gone},
        )
    made = await flow.post(manager, "/flows", document_type="contacts.contact", name="Kontak")
    flow.id = made.json()["id"]
    draft = (await flow.draft(manager))["id"]
    r = await flow.route(manager, draft, 1, "salary")
    assert _code(r) == (422, "approval.condition_restricted")
    # Field yang belum ada juga ditolak: syarat tidak bisa ditanam sebelum fieldnya dibatasi.
    r = await flow.route(manager, draft, 1, "never_defined")
    assert _code(r) == (422, "approval.condition_invalid")


async def test_readers_do_not_see_conditions_on_fields_hidden_from_them(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, flow: Flow,
) -> None:  # fmt: skip
    """#410: dari syarat dan jenjang yang terpilih, pembaca alur bisa menebak rentang nilainya."""

    async def member(*extra: str) -> tuple[dict[str, str], UUID]:
        user, email, _, role = await add_member(
            admin_engine, world.tenant_id, scope_all=True,
            permissions=["core.approval.view", "contacts.contact.view", *extra],
        )  # fmt: skip
        assert role is not None
        return await tenant_headers(app, client, user, email, world.tenant_id), role

    owner = await _owner(app, client, admin_engine, world)
    reader, _ = await member()
    insider, role = await member()
    manager, _ = await member("core.approval.configure")
    model = {"model_key": "contacts.contact"}
    await define(factory, world.tenant_id, "salary", visible_role_ids=[role], **model)
    await define(factory, world.tenant_id, "region", **model)
    dropped = await define(factory, world.tenant_id, "dropped", **model)
    flow.id = (
        await flow.post(owner, "/flows", document_type="contacts.contact", name="Kontak")
    ).json()["id"]
    draft = (await flow.draft(owner))["id"]
    for priority, key in ((1, "salary"), (2, "region"), (3, "dropped"), (9, None)):
        assert (await flow.route(owner, draft, priority, key, "77")).status_code == 201
    assert (await flow.post(owner, f"/versions/{draft}/publish")).status_code == 200
    async with admin_engine.begin() as conn:  # ikut terhapus bersama company-nya (#323)
        await conn.execute(
            text("DELETE FROM custom_field_definitions WHERE id = :i"), {"i": dropped}
        )

    async def seen(who: dict[str, str]) -> dict[int, tuple[bool, bool]]:
        r = await client.get(f"{API}/flows/{flow.id}", headers=who)
        assert r.status_code == 200, r.text
        [version] = r.json()["versions"]
        return {
            x["priority"]: (x["condition"] is not None, x["condition_hidden"])
            for x in version["routes"]
        }

    shown, hidden, default = (True, False), (False, True), (False, False)
    assert await seen(reader) == {1: hidden, 2: shown, 3: hidden, 9: default}
    assert await seen(insider) == {1: shown, 2: shown, 3: hidden, 9: default}
    for who in (manager, owner):  # pengatur alur harus bisa mengelola syaratnya
        assert await seen(who) == {1: shown, 2: shown, 3: shown, 9: default}


async def test_usage_names_the_published_flows_that_depend_on_a_field(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, flow: Flow,
) -> None:  # fmt: skip
    """#410: Owner yang membatasi field perlu tahu alur mana yang masih membocorkan nilainya."""
    owner = await _owner(app, client, admin_engine, world)
    model = {"model_key": "contacts.contact"}
    ids = {
        "salary": await define(factory, world.tenant_id, "salary", **model),
        "region": await define(factory, world.tenant_id, "region", **model),
        "only_y": await define(
            factory, world.tenant_id, "salary", company_id=world.company_y, **model
        ),
        # Key sama di jenis data lain tidak dipakai alur Kontak.
        "other": await define(factory, world.tenant_id, "salary", model_key="org.company"),
    }

    async def flows(key: str) -> list[str]:
        r = await client.get(f"/api/v1/fields/definitions/{ids[key]}/usage", headers=owner)
        assert r.status_code == 200, r.text
        return list(r.json()["flows"])

    async def make(name: str, key: str, company: UUID | None) -> str:
        flow.id = (
            await flow.post(
                owner, "/flows", document_type="contacts.contact", name=name,
                company_id=str(company) if company else None,
            )
        ).json()["id"]  # fmt: skip
        draft = str((await flow.draft(owner))["id"])
        for priority, field in ((1, key), (9, None)):
            assert (await flow.route(owner, draft, priority, field)).status_code == 201
        return draft

    draft = await make("Semua", "salary", None)
    assert await flows("salary") == []  # draf belum memilih jalur untuk siapa pun
    assert (await flow.post(owner, f"/versions/{draft}/publish")).status_code == 200
    draft = await make("Khusus X", "salary", world.company_x)
    assert (await flow.post(owner, f"/versions/{draft}/publish")).status_code == 200
    assert await flows("salary") == ["Khusus X", "Semua"]
    assert await flows("only_y") == ["Semua"]
    assert await flows("region") == await flows("other") == []


async def test_request_does_not_copy_custom_field_values(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, flow: Flow,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    model = {"model_key": "contacts.contact"}
    await define(factory, world.tenant_id, "hobby", personal=True, **model)
    await define(factory, world.tenant_id, "region", **model)
    flow.id = (
        await flow.post(owner, "/flows", document_type="contacts.contact", name="Kontak")
    ).json()["id"]
    draft = (await flow.draft(owner))["id"]
    for priority, key in ((1, "hobby"), (2, "region"), (9, None)):
        assert (await flow.route(owner, draft, priority, key, "Lain")).status_code == 201
    assert (await flow.post(owner, f"/versions/{draft}/publish")).status_code == 200

    secret = f"Memancing-{uuid4().hex[:6]}"
    body = {
        "company_id": str(world.company_x), "code": "C1", "name": "PT Satu", "kind": "customer",
        "custom_fields": {"hobby": secret, "region": "Barat"},
    }  # fmt: skip
    made = await client.post(CONTACTS, headers=owner, json=body)
    assert made.status_code == 201, made.text
    sent = await client.post(
        f"{CONTACTS}/{made.json()['id']}/submit",
        headers=owner | {"If-Match": made.headers["etag"]},
    )
    assert (sent.status_code, sent.json()["approval_status"]) == (200, "pending")
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT q.context_snapshot AS context, q::text AS whole, r.priority"
                    " FROM approval_requests q JOIN approval_flow_routes r ON r.id = q.route_id"
                    " WHERE q.tenant_id = :t"
                ),
                {"t": world.tenant_id},
            )
        ).one()
    # Jalur tetap dipilih dari nilainya; pengajuan hanya mencatat jalur itu.
    assert (row.priority, row.context) == (1, {})
    assert secret not in row.whole and "Barat" not in row.whole
