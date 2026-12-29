# ruff: noqa: F811
"""Mengunggah lampiran dihitung sebagai mengubah isi dokumen berpersetujuan (#325, ADR 0018 §6)."""

from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.adapters.storage import MemoryStorage, UrlSigner
from app.core.ports.providers import get_storage
from app.core.tenancy.context import DataScope, tenant_context
from app.framework.approval import note_file_editors
from app.modules.contacts.contact_service import ContactService
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_contacts import ready  # noqa: F401
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _code, _owner, factory  # noqa: F401
from tests.integration.test_resource_attachments import attach

API = "/api/v1/contacts/contacts"
FLOWS = "/api/v1/approval"
CONTACT = "contacts.contact"
SELF = (403, "approval.self_approval")
PERMISSIONS = [
    *("core.approval.view", "core.approval.approve", "contacts.contact.view"),
    *("contacts.contact.edit", "core.attachments.view", "core.attachments.create"),
]


async def test_the_uploader_cannot_approve_the_document(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None,
) -> None:  # fmt: skip
    storage = MemoryStorage(UrlSigner("test-secret-not-real-0123456789abcdef"))
    app.dependency_overrides[get_storage] = lambda: storage
    owner = await _owner(app, client, admin_engine, world)
    boss_id, email, _, role = await add_member(
        admin_engine, world.tenant_id, scope_all=True, permissions=PERMISSIONS
    )
    boss = await tenant_headers(app, client, boss_id, email, world.tenant_id)

    async def call(method: str, url: str, who: dict[str, str] = owner, **kw: Any) -> httpx.Response:
        return await client.request(method, url, headers=who, **kw)

    body: dict[str, Any] = {"document_type": CONTACT, "name": "Kontak"}
    flow = (await call("POST", f"{FLOWS}/flows", json=body)).json()["id"]
    version = (await call("POST", f"{FLOWS}/flows/{flow}/versions")).json()["id"]
    body = {"name": "Umum", "priority": 1}
    route = (await call("POST", f"{FLOWS}/versions/{version}/routes", json=body)).json()["id"]
    body = {"level_no": 1, "name": "Atasan", "approver_type": "role", "role_id": str(role)}
    assert (await call("POST", f"{FLOWS}/routes/{route}/levels", json=body)).status_code == 201
    assert (await call("POST", f"{FLOWS}/versions/{version}/publish")).status_code == 200

    async def create(code: str) -> str:
        body = {"company_id": str(world.company_x), "code": code, "name": code, "kind": "customer"}
        return str((await call("POST", API, json=body)).json()["id"])

    async def upload(record: str, by: dict[str, str], confirm: dict[str, str]) -> None:
        sent = await attach(
            client, storage, world.tenant_id, by, CONTACT, record, confirm_as=confirm
        )
        assert sent.status_code == 200, sent.text

    async def submit_and_decide(record: str) -> tuple[int, str | None]:
        tag = (await call("GET", f"{API}/{record}")).headers["etag"]
        sent = await call("POST", f"{API}/{record}/submit", owner | {"If-Match": tag})
        assert sent.json()["approval_status"] == "pending", sent.text
        async with admin_engine.connect() as conn:
            query = "SELECT id FROM approval_requests WHERE document_id = :i AND status = 'pending'"
            request = await conn.scalar(text(query), {"i": UUID(record)})
        keyed = boss | {"Idempotency-Key": str(uuid4())}
        url = f"{FLOWS}/requests/{request}/approve"
        done = await call("POST", url, keyed, json={"expected_level": 1})
        return done.status_code, done.json().get("code")

    # Mengunggah sendiri, dan berkas miliknya yang dikonfirmasi orang lain, sama-sama dihitung.
    for code, confirm in (("C1", boss), ("C2", owner)):
        record = await create(code)
        tag = (await call("GET", f"{API}/{record}")).headers["etag"]
        await upload(record, boss, confirm)
        # Form yang sedang terbuka tetap bisa disimpan setelah mengunggah.
        saved = await call(
            "PATCH", f"{API}/{record}", owner | {"If-Match": tag}, json={"name": "PT Baru"}
        )
        assert (saved.status_code, saved.json()["version"]) == (200, 2), saved.text
        assert await submit_and_decide(record) == SELF

    # Tanpa mengunggah ia boleh menyetujui; unggahan sesudahnya dihitung di putaran berikutnya.
    record = await create("C3")
    assert await submit_and_decide(record) == (200, None)
    before = await call("GET", f"{API}/{record}")
    await upload(record, boss, boss)
    after = await call("GET", f"{API}/{record}")
    assert after.json() == before.json()  # tetap disetujui; versi dan waktu ubah tidak bergerak
    assert after.json()["approval_status"] == "approved"
    tag = after.headers["etag"]
    edited = await call("PATCH", f"{API}/{record}", owner | {"If-Match": tag}, json={"name": "X"})
    assert edited.json()["approval_status"] == "draft"
    assert await submit_and_decide(record) == SELF


async def test_the_note_stays_in_its_tenant_and_survives_the_next_change(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, factory: Factory,
    ready: None,
) -> None:  # fmt: skip
    owner = await _owner(app, client, admin_engine, world)
    body = {"company_id": str(world.company_x), "code": "C1", "name": "C1", "kind": "customer"}
    record = UUID((await client.post(API, headers=owner, json=body)).json()["id"])
    uploader, editor = uuid4(), uuid4()

    async def noted() -> list[UUID]:
        async with admin_engine.connect() as conn:
            query = text("SELECT approval_editors FROM contacts WHERE id = :i")
            return list(await conn.scalar(query, {"i": record}) or [])

    (creator,) = await noted()
    async with factory() as s:
        with tenant_context(uuid4()):
            await note_file_editors(s, CONTACT, record, (uploader,))
            await s.commit()
    assert await noted() == [creator]
    async with factory() as s:
        with tenant_context(world.tenant_id, user_id=editor, scope=DataScope(all=True)):
            contact = await ContactService(s).get(record)
            for _ in range(2):  # diulang (dan tanpa pelaku) tidak menambah apa pun
                await note_file_editors(s, CONTACT, record, (uploader, uploader, None))
            await note_file_editors(s, "org.company", record, (uuid4(),))
            contact.name = "PT Baru"  # objek yang sudah termuat tidak menimpa catatannya
            await s.commit()
    assert await noted() == [creator, uploader, editor]

    # Berkas dikonfirmasi setelah orang lain membaca data dan sebelum ia menyimpannya.
    late, writer = uuid4(), uuid4()
    async with factory() as reading, factory() as s:
        with tenant_context(world.tenant_id, user_id=writer, scope=DataScope(all=True)):
            contact = await ContactService(reading).get(record)
            await note_file_editors(s, CONTACT, record, (late,))
            await s.commit()
            contact.name = "PT Lain"
            await reading.flush()
            assert contact.approval_editors[-2:] == [late, writer]  # termuat ulang tanpa lazy load
            await reading.commit()
    assert await noted() == [creator, uploader, editor, late, writer]
