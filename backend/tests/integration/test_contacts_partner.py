# ruff: noqa: F811
"""Kontak sebagai master partner (#422, MD-01): termin, alamat, orang kontak, dan cabangnya."""

import asyncio
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.tenancy.context import DataScope, tenant_context
from app.modules.contacts.address_service import AddressService
from app.modules.contacts.contact_service import ContactService
from app.modules.contacts.generated.schemas import AddressCreate, ContactUpdate
from app.modules.iam.services import ScopeSpec
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _branch, _code, _member, _owner, factory  # noqa: F401
from tests.isolation.generated import enable_generated_modules

API = "/api/v1/contacts"
TAG = {"If-Match": '"1"'}
CHILDREN = ("addresses", "persons")
PRIVATE = {
    "addresses": {
        "name": "Rumah Rahasia", "line": "Jalan Rahasia 1", "city": "Kota Rahasia",
        "postal_code": "99999", "phone": "+62811000111",
    },
    "persons": {
        "name": "Budi Rahasia", "email": "rahasia@contoh.test", "phone": "+62811000222",
        "notes": "Catatan rahasia",
    },
}  # fmt: skip


@pytest.fixture
async def ready(admin_engine: AsyncEngine, app: Any, world: World, att_tables: None) -> None:
    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)


class Partner:
    """Pemilik tenant dengan dua cabang di company X."""

    def __init__(
        self, client: httpx.AsyncClient, world: World, headers: dict[str, str],
        own: UUID, far: UUID,
    ) -> None:  # fmt: skip
        self.client, self.world, self.headers = client, world, headers
        self.own, self.far = own, far

    async def post(self, path: str, **body: Any) -> dict[str, Any]:
        made = await self.client.post(f"{API}/{path}", headers=self.headers, json=body)
        assert made.status_code == 201, made.text
        return dict(made.json())

    async def get(self, path: str) -> dict[str, Any]:
        found = await self.client.get(f"{API}/{path}", headers=self.headers)
        assert found.status_code == 200, found.text
        return dict(found.json())

    async def contact(self, code: str, branch: UUID | None, **more: Any) -> str:
        body = {"company_id": str(self.world.company_x), "code": code, "name": f"PT {code}"}
        body |= {"kind": "customer", "branch_id": str(branch) if branch else None}
        return str((await self.post("contacts", **body | more))["id"])

    def body(self, kind: str, contact: str, code: str, **more: Any) -> dict[str, Any]:
        body = {"company_id": str(self.world.company_x), "contact_id": contact, "code": code}
        body |= PRIVATE[kind] | ({"kind": "shipping"} if kind == "addresses" else {})
        return body | more

    async def child(self, kind: str, contact: str, code: str) -> str:
        return str((await self.post(kind, **self.body(kind, contact, code)))["id"])

    async def change(self, path: str, **body: Any) -> httpx.Response:
        tag = (await self.client.get(f"{API}/{path}", headers=self.headers)).headers["etag"]
        headers = self.headers | {"If-Match": tag}
        return await self.client.patch(f"{API}/{path}", headers=headers, json=body)

    async def remove(self, path: str) -> None:
        tag = (await self.client.get(f"{API}/{path}", headers=self.headers)).headers["etag"]
        headers = self.headers | {"If-Match": tag}
        gone = await self.client.delete(f"{API}/{path}", headers=headers)
        assert gone.status_code == 204, gone.text


@pytest.fixture
async def partner(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> Partner:  # fmt: skip
    headers = await _owner(app, client, admin_engine, world)
    own = await _branch(factory, world, world.company_x, "GX")
    far = await _branch(factory, world, world.company_x, "GZ")
    return Partner(client, world, headers, own, far)


async def test_partner_kind_and_payment_terms(partner: Partner) -> None:
    term = await partner.post("payment-terms", code="N30", name="30 hari", days=30)
    contact = await partner.contact("C1", None, kind="both", payment_term_id=term["id"])
    record = await partner.get(f"contacts/{contact}")
    assert (record["kind"], record["payment_term_id_label"]) == ("both", "30 hari")
    bad = await partner.client.post(
        f"{API}/payment-terms", headers=partner.headers,
        json={"code": "NEG", "name": "x", "days": -1},
    )  # fmt: skip
    assert bad.status_code == 422, bad.text
    url = f"{API}/payment-terms/{term['id']}"
    in_use = await partner.client.delete(url, headers=partner.headers | TAG)
    assert _code(in_use) == (409, "record.in_use")


async def test_children_always_carry_the_branch_of_their_contact(partner: Partner) -> None:
    contact = await partner.contact("C1", partner.own)
    ids = {kind: await partner.child(kind, contact, "A") for kind in CHILDREN}
    binned = await partner.child("addresses", contact, "B")
    await partner.remove(f"addresses/{binned}")
    for kind, record in ids.items():
        got = await partner.get(f"{kind}/{record}")
        assert (got["branch_id"], got["branch_id_label"]) == (str(partner.own), "Cabang GX")
        # Cabang tidak bisa dikirim klien, dan rincian tidak pindah kontak.
        url = f"{API}/{kind}"
        sent = partner.body(kind, contact, "Z", branch_id=str(partner.far))
        assert (
            await partner.client.post(url, headers=partner.headers, json=sent)
        ).status_code == 422
        for change in ({"branch_id": str(partner.far)}, {"contact_id": contact}):
            assert (await partner.change(f"{kind}/{record}", **change)).status_code == 422

    for branch in (partner.far, None, partner.far):
        value = str(branch) if branch else None
        moved = await partner.change(f"contacts/{contact}", branch_id=value)
        assert moved.status_code == 200, moved.text
        for kind, record in ids.items():
            assert (await partner.get(f"{kind}/{record}"))["branch_id"] == value
    # Yang sedang di Recycle Bin ikut pindah, jadi pulih di cabang yang benar.
    url = f"/api/v1/recycle-bin/contacts_addresses/{binned}/restore"
    back = await partner.client.post(url, headers=partner.headers)
    assert back.status_code == 200, back.text
    assert (await partner.get(f"addresses/{binned}"))["branch_id"] == str(partner.far)


async def test_a_branch_user_never_reaches_children_of_another_branch(
    app: Any, partner: Partner, admin_engine: AsyncEngine,
) -> None:  # fmt: skip
    near = await partner.contact("OWN", partner.own)
    other = await partner.contact("FAR", partner.far)
    shared = await partner.contact("ALL", None)
    ids = {
        (kind, contact): await partner.child(kind, contact, f"{n}")
        for n, contact in enumerate((near, other, shared))
        for kind in CHILDREN
    }
    client, world = partner.client, partner.world
    actions = ("view", "create", "edit", "delete", "export", "import", "restore")
    codes = [f"contacts.{m}.{a}" for m in ("contact", "address", "person") for a in actions]
    who = await _member(
        app, client, admin_engine, world, [*codes, "org.branch.view"],
        [ScopeSpec(company_id=world.company_x, branch_id=partner.own)],
    )  # fmt: skip
    for kind in CHILDREN:
        listed = (await client.get(f"{API}/{kind}", headers=who)).json()["items"]
        assert [r["id"] for r in listed] == [ids[kind, near]]
        out = await client.get(
            f"{API}/{kind}/export", headers=who, params={"format": "csv", "columns": "code"}
        )
        assert out.text.splitlines()[1:] == ["0"], out.text  # hanya milik cabangnya
        for contact in (other, shared):
            url = f"{API}/{kind}/{ids[kind, contact]}"
            for answer in (
                await client.get(url, headers=who),
                await client.patch(url, headers=who | TAG, json={"name": "X"}),
                await client.delete(url, headers=who | TAG),
            ):
                assert answer.status_code == 404, (kind, answer.request.method, answer.text)
            sent = partner.body(kind, contact, "NEW")
            made = await client.post(f"{API}/{kind}", headers=who, json=sent)
            assert _code(made) == (422, "record.reference_invalid")
        made = await client.post(f"{API}/{kind}", headers=who, json=partner.body(kind, near, "NEW"))
        assert made.status_code == 201, made.text
        assert made.json()["branch_id"] == str(partner.own)


async def test_deleting_and_restoring_a_contact_takes_its_children(
    partner: Partner, admin_engine: AsyncEngine
) -> None:
    contact = await partner.contact("C1", partner.own)
    ids = {kind: await partner.child(kind, contact, "A") for kind in CHILDREN}
    earlier = await partner.child("persons", contact, "B")
    await partner.remove(f"persons/{earlier}")
    await partner.remove(f"contacts/{contact}")
    client, headers = partner.client, partner.headers
    for kind, record in ids.items():
        assert (await client.get(f"{API}/{kind}/{record}", headers=headers)).status_code == 404
        alone = f"/api/v1/recycle-bin/contacts_{kind}/{record}/restore"
        assert (await client.post(alone, headers=headers)).status_code == 409
    back = await client.post(f"/api/v1/recycle-bin/contacts/{contact}/restore", headers=headers)
    assert back.status_code == 200, back.text
    for kind, record in ids.items():
        await partner.get(f"{kind}/{record}")
    assert (await client.get(f"{API}/persons/{earlier}", headers=headers)).status_code == 404


async def test_changing_children_leaves_the_contact_approval_alone(partner: Partner) -> None:
    contact = await partner.contact("C1", None)
    done = await partner.client.post(
        f"{API}/contacts/{contact}/submit", headers=partner.headers | TAG
    )
    assert done.json()["approval_status"] == "approved", done.text
    before = await partner.get(f"contacts/{contact}")
    address = await partner.child("addresses", contact, "A")
    assert (await partner.change(f"addresses/{address}", is_default=True)).status_code == 200
    assert await partner.get(f"contacts/{contact}") == before


async def test_import_updates_children_matched_by_contact(
    partner: Partner, admin_engine: AsyncEngine
) -> None:
    contact = await partner.contact("C1", partner.own)
    person = await partner.child("persons", contact, "P1")
    async with admin_engine.connect() as conn:
        company = await conn.scalar(
            text("SELECT code FROM companies WHERE id = :i"), {"i": partner.world.company_x}
        )
    sheet = f"company_id,contact_id,code,name,position\n{company},C1,P1,Ani,Staf\n"
    sheet += f"{company},C1,P2,Cici,Kasir\n"
    done = await partner.client.post(
        f"{API}/persons/import",
        headers=partner.headers | {"Content-Type": "application/octet-stream"},
        params={"dry_run": "false"},
        content=sheet,
    )
    assert done.status_code == 200, done.text
    assert (done.json()["created"], done.json()["updated"]) == (1, 1), done.text
    assert (await partner.get(f"persons/{person}"))["position"] == "Staf"
    rows = (await partner.get("persons"))["items"]
    assert {r["branch_id"] for r in rows} == {str(partner.own)}


async def test_personal_child_values_never_reach_the_audit_log(
    partner: Partner, admin_engine: AsyncEngine
) -> None:
    contact = await partner.contact("C1", partner.own)
    ids = {kind: await partner.child(kind, contact, "A") for kind in CHILDREN}
    for kind, record in ids.items():
        changed = {k: f"{v[:6]} baru" for k, v in PRIVATE[kind].items() if k != "postal_code"}
        changed |= {"email": "baru@contoh.test"} if "email" in changed else {}
        assert (await partner.change(f"{kind}/{record}", **changed)).status_code == 200
    assert (await partner.change(f"contacts/{contact}", branch_id=None)).status_code == 200
    for kind in CHILDREN:
        await partner.remove(f"{kind}/{ids[kind]}")
    async with admin_engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT entity_type, action, to_jsonb(a)::text AS body FROM audit_log a "
                "WHERE tenant_id = :t AND entity_type IN ('contacts_addresses', 'contacts_persons')"
            ),
            {"t": partner.world.tenant_id},
        )
        events = rows.all()
    assert {r.action for r in events} >= {"create", "update", "delete"}
    secrets = [v[:6] for values in PRIVATE.values() for v in values.values()]
    for row in events:
        for secret in [*secrets, "baru@contoh"]:
            assert secret not in row.body, (row.entity_type, row.action, secret)


async def test_a_child_waits_for_its_contact_moving_branch(
    partner: Partner, factory: Factory
) -> None:
    """Tanpa kunci, alamat yang dibuat bersamaan menyalin cabang lama dan tertinggal."""
    world = partner.world
    contact = UUID(await partner.contact("C1", partner.own))
    data = AddressCreate.model_validate(partner.body("addresses", str(contact), "A"))
    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as a, factory() as b:
            await ContactService(a).update(
                contact, ContactUpdate(branch_id=partner.far), expected_version=1
            )
            waiting = asyncio.create_task(AddressService(b).create(data))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await a.commit()
            made = await waiting
            assert made.branch_id == partner.far
            await b.commit()
