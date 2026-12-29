# ruff: noqa: F811
"""Lampiran sumber daya terdaftar mengikuti izin, scope, dan umur record induknya (CORE-ATT-04)."""

from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.adapters.storage import MemoryStorage
from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.framework.attachments.access import ParentAccessRegistry, parent_access
from app.framework.attachments.models import Attachment
from app.framework.attachments.service import upload_key
from app.framework.resource_attachments import register_resource_attachments
from app.framework.resource_registry import resources
from app.modules.iam.services import ScopeSpec
from app.modules.org.attachments import CompanyAttachmentAccess
from tests.integration.iam_helpers import World, build_world
from tests.integration.test_attachments import PDF, Factory, att_tables  # noqa: F401
from tests.integration.test_attachments_api import (  # noqa: F401
    API,
    ATT,
    _hdr,
    _same,
    app,
    client,
    storage,
    world,
)
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

READ, WRITE = "org.branch.view", "org.branch.edit"
Headers = dict[str, str]


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None, att_tables: None, org_tables: None) -> Any:
    return session_factory


async def attach(
    client: httpx.AsyncClient,
    storage: MemoryStorage,
    tenant_id: UUID,
    headers: Headers,
    model: str,
    parent: Any,
    *,
    confirm_as: Headers | None = None,
) -> httpx.Response:
    """Unggah lengkap (tiket, PUT, konfirmasi); tiket yang ditolak dikembalikan apa adanya."""
    body = {"parent_model": model, "parent_id": str(parent), "filename": "kontrak.pdf"}
    ticket = await client.post(
        f"{API}/uploads", json=body | {"size_bytes": len(PDF)}, headers=headers
    )
    if ticket.status_code != 201:
        return ticket
    made = ticket.json()["attachment"]["id"]
    with tenant_context(tenant_id):
        await storage.put(upload_key(UUID(made)), PDF, "application/octet-stream")
    return await client.post(f"{API}/{made}/confirm", headers=confirm_as or headers)


async def names(client: httpx.AsyncClient, headers: Headers, model: str, parent: Any) -> Any:
    params = {"parent_model": model, "parent_id": str(parent)}
    found = await client.get(API, params=params, headers=headers)
    return found if found.status_code != 200 else [a["filename"] for a in found.json()]


def test_every_resource_accepts_attachments(app: Any) -> None:
    for key in resources:
        assert resources.require(key).model.__attachment_parent__ == key
        assert parent_access.is_registered(key)


def test_a_mismatched_parent_key_stops_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    model = resources.require("org.branch").model
    # Salah salin kunci lain yang sah tidak boleh lolos diam-diam.
    for wrong in ("org.other", "org.company"):
        monkeypatch.setattr(model, "__attachment_parent__", wrong)
        with pytest.raises(ValueError, match=r"must be 'org\.branch'"):
            register_resource_attachments(parent_access)


def test_a_checker_without_its_model_stops_startup() -> None:
    registry = ParentAccessRegistry()
    registry.register("sales.invoice", CompanyAttachmentAccess())
    with pytest.raises(ValueError, match=r"__attachment_parent__ = 'sales\.invoice'"):
        register_resource_attachments(registry)


def test_two_models_cannot_share_one_parent_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # Bukan sumber daya terdaftar, jadi tidak tertangkap pemeriksaan kunci per sumber daya.
    monkeypatch.setattr(Attachment, "__attachment_parent__", "org.branch", raising=False)
    with pytest.raises(ValueError, match=r"several models .* 'org\.branch'"):
        register_resource_attachments(parent_access)


async def test_access_follows_the_parent_record(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    storage: MemoryStorage,
) -> None:
    async def member(*perms: str, **scope: UUID) -> Headers:
        scopes = [ScopeSpec(**scope)] if scope else None
        return await _hdr(app, client, admin_engine, world.tenant_id, [*ATT, *perms], scopes)

    async def put(who: Headers, parent: UUID) -> httpx.Response:
        return await attach(client, storage, world.tenant_id, who, "org.branch", parent)

    full = await member(READ, WRITE)
    done = await put(full, world.branch_a)
    assert (done.status_code, done.json()["status"]) == (200, "ready"), done.text
    assert await names(client, full, "org.branch", world.branch_a) == ["kontrak.pdf"]
    url = f"{API}/{done.json()['id']}/download-url"
    assert (await client.get(url, headers=full)).status_code == 200

    # Izin induk diperiksa sebelum keberadaannya: jawaban sama untuk yang ada maupun tidak.
    blind = await member()
    seen = [await names(client, blind, "org.branch", p) for p in (world.branch_a, uuid7())]
    assert _same(*seen) and seen[0].status_code == 403
    assert (await client.get(url, headers=blind)).status_code == 404
    reader = await member(READ)
    assert await names(client, reader, "org.branch", world.branch_a) == ["kontrak.pdf"]
    assert (await put(reader, world.branch_a)).status_code == 403

    # Di luar scope = tidak ada.
    near = await member(READ, WRITE, company_id=world.company_x, branch_id=world.branch_b)
    hidden = await names(client, near, "org.branch", world.branch_a)
    assert hidden.status_code == 404 and _same(
        hidden, await names(client, near, "org.branch", uuid7())
    )
    assert (await put(near, world.branch_a)).status_code == 404
    assert (await client.get(url, headers=near)).status_code == 404
    assert (await put(near, world.branch_b)).status_code == 200

    # Terlihat tetapi di luar scope tulis = ditolak: scope satu gudang membaca induknya saja.
    codes = [f"org.{m}.{a}" for m in ("company", "warehouse") for a in ("view", "edit")]
    keeper = await member(*codes, company_id=world.company_x, warehouse_id=world.wh_a)
    for model, parent in (("org.company", world.company_x), ("org.warehouse", world.wh_a)):
        assert await names(client, keeper, model, parent) == []
        denied = await attach(client, storage, world.tenant_id, keeper, model, parent)
        assert (denied.status_code, denied.json()["code"]) == (403, "scope.denied")

    # Tenant lain, dan company aktif yang berbeda: sama dengan tidak ada.
    foreign = await build_world(admin_engine)
    stranger = await _hdr(app, client, admin_engine, foreign.tenant_id, [*ATT, READ, WRITE])
    assert (await names(client, stranger, "org.branch", world.branch_a)).status_code == 404
    assert (await put(stranger, world.branch_a)).status_code == 404
    assert (await client.get(url, headers=stranger)).status_code == 404
    elsewhere = full | {"X-Company-Id": str(world.company_y)}
    assert (await names(client, elsewhere, "org.branch", world.branch_a)).status_code == 404
    assert (await put(elsewhere, world.branch_a)).status_code == 404


async def test_confirming_outside_the_write_scope_looks_like_a_missing_ticket(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    storage: MemoryStorage,
) -> None:
    perms = [*ATT, "org.warehouse.view", "org.warehouse.edit"]
    full = await _hdr(app, client, admin_engine, world.tenant_id, perms)
    body = {"parent_model": "org.warehouse", "parent_id": str(world.wh_a), "filename": "a.pdf"}
    ticket = await client.post(f"{API}/uploads", json=body | {"size_bytes": 9}, headers=full)
    scopes = [ScopeSpec(company_id=world.company_x, warehouse_id=world.wh_a)]
    keeper = await _hdr(app, client, admin_engine, world.tenant_id, perms, scopes)
    seen = [
        await client.post(f"{API}/{i}/confirm", headers=keeper)
        for i in (ticket.json()["attachment"]["id"], uuid7())
    ]
    assert _same(*seen) and seen[0].status_code == 404


async def test_attachments_are_deleted_and_restored_with_the_record(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    storage: MemoryStorage,
) -> None:
    perms = [*ATT, *(f"org.warehouse.{a}" for a in ("view", "edit", "delete"))]
    perms += ["core.recycle.view", "core.recycle.restore"]
    who = await _hdr(app, client, admin_engine, world.tenant_id, perms)
    done = await attach(client, storage, world.tenant_id, who, "org.warehouse", world.wh_x)
    assert done.status_code == 200, done.text
    url = f"{API}/{done.json()['id']}/download-url"

    record = f"/api/v1/org/warehouses/{world.wh_x}"
    gone = await client.delete(record, headers=who | {"If-Match": '"1"'})
    assert gone.status_code == 204, gone.text
    assert (await names(client, who, "org.warehouse", world.wh_x)).status_code == 404
    assert (await client.get(url, headers=who)).status_code == 404

    back = await client.post(f"/api/v1/recycle-bin/warehouses/{world.wh_x}/restore", headers=who)
    assert back.status_code == 200, back.text
    assert await names(client, who, "org.warehouse", world.wh_x) == ["kontrak.pdf"]
    assert (await client.get(url, headers=who)).status_code == 200


async def test_metadata_offers_the_panel(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    async def panels(*perms: str) -> Any:
        who = await _hdr(app, client, admin_engine, world.tenant_id, [READ, *perms])
        return (await client.get("/api/v1/meta/models/org.branch", headers=who)).json()["panels"]

    assert await panels(WRITE, "core.attachments.create") == []
    assert await panels(*ATT) == [{"key": "attachments", "upload": False, "delete": False}]
    panel = {"key": "attachments", "upload": True, "delete": False}
    assert await panels(*ATT, WRITE) == [panel]
    assert await panels(*ATT, WRITE, "core.attachments.delete") == [panel | {"delete": True}]
