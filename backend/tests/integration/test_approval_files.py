# ruff: noqa: F811
"""Lampiran pada dokumen berpersetujuan (#319, #325; ADR 0009, ADR 0018 §6)."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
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
from tests.integration.test_resource_attachments import API as FILES
from tests.integration.test_resource_attachments import Headers, attach

API = "/api/v1/contacts/contacts"
FLOWS = "/api/v1/approval"
CONTACT = "contacts.contact"
SELF = (403, "approval.self_approval")
PERMISSIONS = [
    *("core.approval.view", "core.approval.approve", "contacts.contact.view"),
    *("contacts.contact.edit", "core.attachments.view", "core.attachments.create"),
    *("core.attachments.delete", "core.audit.view"),
]


@dataclass
class Desk:
    """Tenant dengan alur satu jenjang untuk Kontak: `owner` mengajukan, `boss` menyetujui."""

    client: httpx.AsyncClient
    admin: AsyncEngine
    world: World
    storage: MemoryStorage
    owner: Headers
    boss: Headers

    async def call(
        self, method: str, url: str, who: Headers | None = None, **kw: Any
    ) -> httpx.Response:
        return await self.client.request(method, url, headers=who or self.owner, **kw)

    async def create(self, code: str) -> str:
        body = {"company_id": str(self.world.company_x), "code": code, "name": code}
        made = await self.call("POST", API, json=body | {"kind": "customer"})
        return str(made.json()["id"])

    async def upload(self, record: str, by: Headers, confirm: Headers | None = None) -> str:
        sent = await attach(
            self.client, self.storage, self.world.tenant_id, by, CONTACT, record, confirm_as=confirm
        )
        assert sent.status_code == 200, sent.text
        return str(sent.json()["id"])

    async def files(self, record: str) -> list[dict[str, Any]]:
        query = {"parent_model": CONTACT, "parent_id": record}
        found: list[dict[str, Any]] = (await self.call("GET", FILES, params=query)).json()
        return found

    async def edit(self, record: str, name: str, tag: str | None = None) -> httpx.Response:
        tag = tag or (await self.call("GET", f"{API}/{record}")).headers["etag"]
        headers = self.owner | {"If-Match": tag}
        return await self.call("PATCH", f"{API}/{record}", headers, json={"name": name})

    async def submit(self, record: str) -> UUID:
        tag = (await self.call("GET", f"{API}/{record}")).headers["etag"]
        sent = await self.call("POST", f"{API}/{record}/submit", self.owner | {"If-Match": tag})
        assert sent.json()["approval_status"] == "pending", sent.text
        async with self.admin.connect() as conn:
            query = "SELECT id FROM approval_requests WHERE document_id = :i AND status = 'pending'"
            return UUID(str(await conn.scalar(text(query), {"i": UUID(record)})))

    async def approve(self, request: UUID) -> tuple[int, str | None]:
        keyed = self.boss | {"Idempotency-Key": str(uuid4())}
        url = f"{FLOWS}/requests/{request}/approve"
        done = await self.call("POST", url, keyed, json={"expected_level": 1})
        return done.status_code, done.json().get("code")

    async def submit_and_decide(self, record: str) -> tuple[int, str | None]:
        return await self.approve(await self.submit(record))


@pytest.fixture
async def desk(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None,
) -> Desk:  # fmt: skip
    storage = MemoryStorage(UrlSigner("test-secret-not-real-0123456789abcdef"))
    app.dependency_overrides[get_storage] = lambda: storage
    owner = await _owner(app, client, admin_engine, world)
    boss_id, email, _, role = await add_member(
        admin_engine, world.tenant_id, scope_all=True, permissions=PERMISSIONS
    )
    boss = await tenant_headers(app, client, boss_id, email, world.tenant_id)
    d = Desk(client, admin_engine, world, storage, owner, boss)
    body: dict[str, Any] = {"document_type": CONTACT, "name": "Kontak"}
    flow = (await d.call("POST", f"{FLOWS}/flows", json=body)).json()["id"]
    version = (await d.call("POST", f"{FLOWS}/flows/{flow}/versions")).json()["id"]
    body = {"name": "Umum", "priority": 1}
    route = (await d.call("POST", f"{FLOWS}/versions/{version}/routes", json=body)).json()["id"]
    body = {"level_no": 1, "name": "Atasan", "approver_type": "role", "role_id": str(role)}
    assert (await d.call("POST", f"{FLOWS}/routes/{route}/levels", json=body)).status_code == 201
    assert (await d.call("POST", f"{FLOWS}/versions/{version}/publish")).status_code == 200
    return d


async def test_the_uploader_cannot_approve_the_document(desk: Desk) -> None:
    # Mengunggah sendiri, dan berkas miliknya yang dikonfirmasi orang lain, sama-sama dihitung.
    for code, confirm in (("C1", desk.boss), ("C2", desk.owner)):
        record = await desk.create(code)
        tag = (await desk.call("GET", f"{API}/{record}")).headers["etag"]
        await desk.upload(record, desk.boss, confirm)
        # Form yang sedang terbuka tetap bisa disimpan setelah mengunggah.
        saved = await desk.edit(record, "PT Baru", tag)
        assert (saved.status_code, saved.json()["version"]) == (200, 2), saved.text
        assert await desk.submit_and_decide(record) == SELF

    # Tanpa mengunggah ia boleh menyetujui; unggahan sesudahnya dihitung di putaran berikutnya.
    record = await desk.create("C3")
    assert await desk.submit_and_decide(record) == (200, None)
    before = await desk.call("GET", f"{API}/{record}")
    await desk.upload(record, desk.boss)
    after = await desk.call("GET", f"{API}/{record}")
    assert after.json() == before.json()  # tetap disetujui; versi dan waktu ubah tidak bergerak
    assert after.json()["approval_status"] == "approved"
    assert (await desk.edit(record, "X")).json()["approval_status"] == "draft"
    assert await desk.submit_and_decide(record) == SELF


async def test_files_are_kept_while_pending_and_approved_and_late_ones_are_marked(
    desk: Desk,
) -> None:
    async def delete(file: str, who: Headers | None = None) -> tuple[int, str | None]:
        done = await desk.call("DELETE", f"{FILES}/{file}", who)
        return done.status_code, None if done.status_code == 204 else done.json()["code"]

    async def late(record: str) -> list[bool]:
        return [f["added_after_approval"] for f in await desk.files(record)]

    record = await desk.create("C1")
    first = await desk.upload(record, desk.owner)
    request = await desk.submit(record)
    assert await delete(first) == (409, "record.approval_pending")
    assert await desk.approve(request) == (200, None)
    assert await delete(first) == (409, "attachment.parent_approved")
    assert await late(record) == [False]

    # Semua yang menyusul setelah persetujuan terakhir ditandai sampai disetujui orang lagi, juga
    # berkas pengganti yang masuk saat datanya sudah kembali ke draf.
    await desk.upload(record, desk.owner)
    assert await late(record) == [False, True]
    assert (await desk.edit(record, "X")).json()["approval_status"] == "draft"
    assert await delete(first) == (204, None)
    await desk.upload(record, desk.owner)
    request = await desk.submit(record)
    assert await late(record) == [True, True]
    # Penyetuju melihat penghapusannya di riwayat data.
    events = (await desk.call("GET", f"/api/v1/audit/records/contacts/{record}")).json()["items"]
    gone = [e for e in events if e["changes"] == {"attachment": "deleted"}]
    assert [(e["action"], e["company_id"]) for e in gone] == [("update", str(desk.world.company_x))]
    assert await desk.approve(request) == (200, None)
    assert await late(record) == [False, False]  # sudah dinilai

    # Menghapus berkas juga mengubah isi: yang menghapus tidak bisa menyetujuinya.
    record = await desk.create("C2")
    gone, kept = await desk.upload(record, desk.owner), await desk.upload(record, desk.owner)
    tag = (await desk.call("GET", f"{API}/{record}")).headers["etag"]
    assert await delete(gone, desk.boss) == (204, None)
    assert [f["id"] for f in await desk.files(record)] == [kept]
    assert (await desk.edit(record, "PT Baru", tag)).status_code == 200
    assert await desk.submit_and_decide(record) == SELF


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
