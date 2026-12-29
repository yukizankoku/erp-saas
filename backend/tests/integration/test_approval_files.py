# ruff: noqa: F811
"""Lampiran pada dokumen berpersetujuan (#319, #325; ADR 0009, ADR 0018 §6)."""

import asyncio
from collections.abc import Coroutine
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
from app.framework.attachments.service import upload_key
from app.modules.contacts.contact_service import ContactService
from app.modules.contacts.generated.models import Contact
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.integration.test_attachments import PDF, att_tables  # noqa: F401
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

    async def ticket(self, record: str) -> str:
        """Berkas yang sudah terkirim tetapi belum dikonfirmasi."""
        body = {"parent_model": CONTACT, "parent_id": record, "filename": "kontrak.pdf"}
        made = await self.call("POST", f"{FILES}/uploads", json=body | {"size_bytes": len(PDF)})
        file = str(made.json()["attachment"]["id"])
        with tenant_context(self.world.tenant_id):
            await self.storage.put(upload_key(UUID(file)), PDF, "application/octet-stream")
        return file

    async def in_order(
        self, record: str, *calls: Coroutine[Any, Any, httpx.Response]
    ) -> list[tuple[int, str | None]]:
        """Jalankan bersamaan dan pastikan semuanya mengantre di dokumen itu sesuai urutannya."""
        waiting = text(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        tasks = []
        async with self.admin.connect() as holder, self.admin.connect() as watch:
            await holder.execute(
                text("SELECT 1 FROM contacts WHERE id = :i FOR UPDATE"), {"i": UUID(record)}
            )
            for number, call in enumerate(calls, start=1):
                tasks.append(asyncio.create_task(call))
                async with asyncio.timeout(2):
                    while await watch.scalar(waiting) != number:
                        await watch.rollback()  # pandangan pg_stat_activity tetap per transaksi
                        await asyncio.sleep(0.02)
            await holder.rollback()
        done = await asyncio.gather(*tasks)
        return [(r.status_code, r.json()["code"] if r.is_error else None) for r in done]

    async def files(self, record: str) -> list[dict[str, Any]]:
        query = {"parent_model": CONTACT, "parent_id": record}
        found: list[dict[str, Any]] = (await self.call("GET", FILES, params=query)).json()
        return found

    async def edit(self, record: str, name: str, tag: str | None = None) -> httpx.Response:
        tag = tag or (await self.call("GET", f"{API}/{record}")).headers["etag"]
        headers = self.owner | {"If-Match": tag}
        return await self.call("PATCH", f"{API}/{record}", headers, json={"name": name})

    async def send(self, record: str) -> httpx.Response:
        tag = (await self.call("GET", f"{API}/{record}")).headers["etag"]
        return await self.call("POST", f"{API}/{record}/submit", self.owner | {"If-Match": tag})

    async def submit(self, record: str) -> UUID:
        sent = await self.send(record)
        assert sent.json()["approval_status"] == "pending", sent.text
        async with self.admin.connect() as conn:
            query = "SELECT id FROM approval_requests WHERE document_id = :i AND status = 'pending'"
            return UUID(str(await conn.scalar(text(query), {"i": UUID(record)})))

    async def decide(self, request: UUID, action: str = "approve") -> httpx.Response:
        keyed = self.boss | {"Idempotency-Key": str(uuid4())}
        body = {"expected_level": 1} | ({} if action == "approve" else {"reason": "Lengkapi dulu"})
        return await self.call("POST", f"{FLOWS}/requests/{request}/{action}", keyed, json=body)

    async def approve(self, request: UUID) -> tuple[int, str | None]:
        done = await self.decide(request)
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


async def test_file_changes_and_decisions_wait_for_each_other(desk: Desk) -> None:
    def delete(file: str) -> Coroutine[Any, Any, httpx.Response]:
        return desk.call("DELETE", f"{FILES}/{file}")

    def confirm(file: str) -> Coroutine[Any, Any, httpx.Response]:
        return desk.call("POST", f"{FILES}/{file}/confirm")

    pending = (409, "record.approval_pending")
    # Pengajuan lebih dulu: berkasnya tidak bisa lagi dihapus atau ditambah.
    record = await desk.create("C1")
    file, late = await desk.upload(record, desk.owner), await desk.ticket(record)
    done = await desk.in_order(record, desk.send(record), delete(file), confirm(late))
    assert done == [(200, None), pending, pending]
    assert [f["id"] for f in await desk.files(record)] == [file]

    # Penghapusan lebih dulu: yang diajukan adalah isi sesudahnya.
    record = await desk.create("C2")
    file = await desk.upload(record, desk.owner)
    assert await desk.in_order(record, delete(file), desk.send(record)) == [
        (204, None),
        (200, None),
    ]
    assert await desk.files(record) == []

    # Persetujuan lebih dulu: berkas yang dinilai tetap ada, dan yang menyusul ditandai.
    record = await desk.create("C3")
    file, late = await desk.upload(record, desk.owner), await desk.ticket(record)
    decide = desk.decide(await desk.submit(record))
    done = await desk.in_order(record, decide, delete(file), confirm(late))
    assert done == [(200, None), (409, "attachment.parent_approved"), (200, None)]
    marks = {f["id"]: f["added_after_approval"] for f in await desk.files(record)}
    assert marks == {file: False, late: True}


async def test_files_of_a_posted_document_cannot_be_deleted(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = await desk.create("C1")
    file = await desk.upload(record, desk.owner)
    monkeypatch.setattr(Contact, "is_posted", lambda self: self.name == "Terposting", raising=False)
    draft = await desk.upload(record, desk.owner)
    assert (await desk.call("DELETE", f"{FILES}/{draft}")).status_code == 204
    async with desk.admin.begin() as conn:
        query = "UPDATE contacts SET name = 'Terposting' WHERE id = :i"
        await conn.execute(text(query), {"i": UUID(record)})
    refused = await desk.call("DELETE", f"{FILES}/{file}")
    assert (refused.status_code, refused.json()["code"]) == (422, "record.posted_locked")
    kept = await desk.upload(record, desk.owner)  # menambah tetap boleh, mis. bukti kirim
    assert [f["id"] for f in await desk.files(record)] == [file, kept]


async def test_the_approver_learns_about_deleted_files(desk: Desk) -> None:
    async def deleted(request: UUID) -> int:
        shown = await desk.call("GET", f"{FLOWS}/requests/{request}", desk.boss)
        return int(shown.json()["files_deleted"])

    async def drop(record: str) -> None:
        file = await desk.upload(record, desk.owner)
        assert (await desk.call("DELETE", f"{FILES}/{file}")).status_code == 204

    record = await desk.create("C1")
    await drop(record)
    first = await desk.submit(record)
    assert await deleted(first) == 0  # belum pernah dinilai siapa pun
    assert (await desk.decide(first, "return")).status_code == 200
    await drop(record)
    await drop(record)
    second = await desk.submit(record)
    assert (await deleted(first), await deleted(second)) == (0, 2)
    # Membatalkan lalu mengajukan lagi tidak menghilangkan pemberitahuannya.
    cancelled = await desk.call("POST", f"{FLOWS}/requests/{second}/cancel", json={})
    assert cancelled.status_code == 200, cancelled.text
    third = await desk.submit(record)
    assert await deleted(third) == 2
    assert await desk.approve(third) == (200, None)  # sudah dinilai: hitungan mulai lagi
    assert (await desk.edit(record, "X")).json()["approval_status"] == "draft"
    assert await deleted(await desk.submit(record)) == 0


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
