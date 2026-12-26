# ruff: noqa: F811
"""API `GET /api/v1/meta/models/{key}` pada PostgreSQL+RLS (ADR 0019 §2, UI-META-2).

Registry uji menjadikan modul `org` non-core agar status modul nonaktif bisa diuji; isolasi
lintas-tenant dijalankan harness (`tests/isolation/specs.py`).
"""

import dataclasses
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.adapters.mailer import MemoryMailer
from app.core.db import get_session
from app.core.modules.manifest import MenuItem, ModuleManifest
from app.core.modules.registry import ModuleRegistry
from app.core.ports.providers import get_access_token_codec, get_mailer
from app.core.security.tokens import AccessTokenCodec
from app.framework import ui_meta
from app.framework.ui_meta import FieldUI
from app.main import create_app
from app.modules.enablement.controllers import get_module_registry
from app.modules.meta import service as meta_service
from app.modules.meta.controllers import get_custom_field_source
from app.modules.meta.ports import CustomFieldDef, CustomFieldSet
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.integration.test_auth import Factory, _client, auth_tables  # noqa: F401
from tests.integration.test_iam import client, iam_tables, world  # noqa: F401
from tests.integration.test_module_enablement import mod_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

URL = "/api/v1/meta/models/org.company"
VIEW = "org.company.view"
CONFIGURE = "core.modules.configure"
SECRET_READ = "org.company.edit"


def _registry(*, core: bool) -> ModuleRegistry:
    menu = (MenuItem(key="org.m", label="org", order=1, route="/org", permission=VIEW),)
    return ModuleRegistry(
        [ModuleManifest(key="org", name="org", version="1", icon="i", core=core, menu=menu)],
        is_view_permission=lambda c: c.endswith(".view"),
    )


class FakeCustomFields:
    def __init__(self) -> None:
        self.defs: list[CustomFieldDef] = []
        self.marker = "m0"
        self.calls: list[dict[str, Any]] = []

    async def definitions(
        self, model_key: str, *, company_id: UUID | None, permissions: frozenset[str], user_id: UUID
    ) -> CustomFieldSet:
        self.calls.append({"key": model_key, "company_id": company_id})
        return CustomFieldSet(tuple(self.defs), self.marker)


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None, mod_tables: None) -> Factory:
    return session_factory


@pytest.fixture
def fake() -> FakeCustomFields:
    return FakeCustomFields()


@pytest.fixture
async def app(factory: Factory, fake: FakeCustomFields) -> Any:
    application = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    application.dependency_overrides[get_session] = _session
    application.dependency_overrides[get_mailer] = lambda: MemoryMailer()
    application.dependency_overrides[get_access_token_codec] = lambda: AccessTokenCodec(
        "t" * 48, 900
    )
    application.dependency_overrides[get_module_registry] = lambda: _registry(core=True)
    application.dependency_overrides[get_custom_field_source] = lambda: fake
    return application


async def _hdr(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World, perms: list[str]
) -> dict[str, str]:
    user_id, email, *_ = await add_member(admin, world.tenant_id, permissions=perms, scope_all=True)
    return await tenant_headers(app, client, user_id, email, world.tenant_id)


def _keys(body: dict[str, Any]) -> list[str]:
    return [f["key"] for f in body["fields"]]


async def test_requires_token(app: Any, client: httpx.AsyncClient) -> None:
    assert (await client.get(URL)).status_code == 401


async def test_actions_follow_permissions_and_cache_headers(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    full = await _hdr(app, client, admin_engine, world, [VIEW, "org.company.create"])
    r = await client.get(URL, headers=full)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "private, no-cache"
    assert r.headers["vary"] == "Authorization, X-Company-Id"
    assert r.headers["etag"].startswith('W/"')
    body = r.json()
    assert body["key"] == "org.company" and body["meta_version"] == 1
    assert body["actions"]["create"] is True and body["actions"]["delete"] is False
    view_only = await _hdr(app, client, admin_engine, world, [VIEW])
    assert (await client.get(URL, headers=view_only)).json()["actions"]["create"] is False


async def test_field_read_and_write_perm_filtering(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ui, model = ui_meta.ui_models()["org.company"]
    patched = dataclasses.replace(
        ui,
        fields={
            **ui.fields,
            "legal_name": FieldUI(read_perm=SECRET_READ),
            "npwp": FieldUI(write_perm=SECRET_READ),
        },
    )
    models = {**ui_meta.ui_models(), "org.company": (patched, model)}
    monkeypatch.setattr(ui_meta, "ui_models", lambda: models)
    monkeypatch.setattr(meta_service, "ui_models", lambda: models)
    low = await _hdr(app, client, admin_engine, world, [VIEW])
    high = await _hdr(app, client, admin_engine, world, [VIEW, SECRET_READ])
    low_body = (await client.get(URL, headers=low)).json()
    high_body = (await client.get(URL, headers=high)).json()
    assert "legal_name" not in _keys(low_body) and "legal_name" in _keys(high_body)
    low_npwp = next(f for f in low_body["fields"] if f["key"] == "npwp")
    high_npwp = next(f for f in high_body["fields"] if f["key"] == "npwp")
    assert low_npwp["readOnly"] is True and high_npwp["readOnly"] is False


async def test_unknown_forbidden_and_disabled_return_identical_404(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    allowed = await _hdr(app, client, admin_engine, world, [VIEW])
    nobody = await _hdr(app, client, admin_engine, world, [CONFIGURE])
    unknown = await client.get("/api/v1/meta/models/nope.nope", headers=allowed)
    forbidden = await client.get(URL, headers=nobody)
    app.dependency_overrides[get_module_registry] = lambda: _registry(core=False)
    disabled = await client.get(URL, headers=allowed)  # modul non-core tanpa aktivasi
    for r in (unknown, forbidden, disabled):
        assert r.status_code == 404 and r.json()["code"] == "meta.model_unknown"
    assert unknown.json() == forbidden.json() == disabled.json()
    assert unknown.headers["content-type"] == forbidden.headers["content-type"]
    assert "etag" not in forbidden.headers and "etag" not in disabled.headers


async def test_if_none_match_returns_304_without_body(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, [VIEW])
    first = await client.get(URL, headers=h)
    etag = first.headers["etag"]
    again = await client.get(URL, headers={**h, "If-None-Match": etag})
    assert again.status_code == 304 and again.content == b""
    assert again.headers["etag"] == etag and again.headers["cache-control"] == "private, no-cache"
    star = await client.get(URL, headers={**h, "If-None-Match": f'"x", {etag}'})
    assert star.status_code == 304
    stale = await client.get(URL, headers={**h, "If-None-Match": 'W/"stale"'})
    assert stale.status_code == 200 and stale.headers["etag"] == etag
    # 304 tak boleh membocorkan: tanpa izin view, If-None-Match valid tetap 404
    nobody = await _hdr(app, client, admin_engine, world, [])
    assert (await client.get(URL, headers={**nobody, "If-None-Match": etag})).status_code == 404


async def test_etag_changes_with_permission_company_and_custom_fields(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    fake: FakeCustomFields,
) -> None:
    h = await _hdr(app, client, admin_engine, world, [VIEW])
    base = (await client.get(URL, headers=h)).headers["etag"]
    assert (await client.get(URL, headers=h)).headers["etag"] == base  # stabil

    more = await _hdr(app, client, admin_engine, world, [VIEW, "org.company.create"])
    assert (await client.get(URL, headers=more)).headers["etag"] != base

    with_company = {**h, "X-Company-Id": str(world.company_x)}
    r = await client.get(URL, headers=with_company)
    assert r.status_code == 200 and r.headers["etag"] != base
    assert fake.calls[-1]["company_id"] == world.company_x

    fake.marker = "m1:1"
    assert (await client.get(URL, headers=h)).headers["etag"] != base


async def test_custom_fields_are_merged(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    fake: FakeCustomFields,
) -> None:
    fake.defs = [
        CustomFieldDef(key="grade", label_id="Tingkat", label_en="Grade", filterable=True),
        CustomFieldDef(
            key="tier",
            label_id="Kelas",
            label_en="Tier",
            type="select",
            options=("a", "b"),
            read_only=True,
        ),
    ]
    h = await _hdr(app, client, admin_engine, world, [VIEW])
    body = (await client.get(URL, headers=h)).json()
    cf = {f["key"]: f for f in body["fields"] if f.get("custom")}
    assert set(cf) == {"cf.grade", "cf.tier"}
    assert cf["cf.grade"]["label"] == {"id": "Tingkat", "en": "Grade"}
    assert cf["cf.grade"]["filterable"] is True and "eq" in cf["cf.grade"]["filterOps"]
    assert cf["cf.tier"]["readOnly"] is True
    assert [o["value"] for o in cf["cf.tier"]["options"]] == ["a", "b"]
    assert _keys(body)[-2:] == ["cf.grade", "cf.tier"]  # custom setelah field model


async def test_default_source_has_no_custom_fields(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    del app.dependency_overrides[get_custom_field_source]
    h = await _hdr(app, client, admin_engine, world, [VIEW])
    body = (await client.get(URL, headers=h)).json()
    assert not [f for f in body["fields"] if f.get("custom")]
