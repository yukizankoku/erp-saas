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
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.adapters.mailer import MemoryMailer
from app.core.db import get_session
from app.core.ids import uuid7
from app.core.modules.manifest import MenuItem, ModuleManifest
from app.core.modules.registry import ModuleRegistry
from app.core.ports.providers import get_access_token_codec, get_mailer
from app.core.security.tokens import AccessTokenCodec
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework import ui_meta
from app.framework.custom_fields.service import (
    FIELDS_CONFIGURE,
    CustomFieldService,
    DefinitionCreate,
    DefinitionUpdate,
)
from app.framework.custom_fields.visibility import FieldAudience
from app.framework.ui_meta import FieldUI
from app.main import create_app
from app.modules.enablement.controllers import get_module_registry
from app.modules.iam.services import ScopeSpec
from app.modules.meta import service as meta_service
from app.modules.meta.controllers import get_custom_field_source
from app.modules.meta.ports import CustomFieldDef, CustomFieldSet, CustomOption
from tests.integration.iam_helpers import World, add_member, build_world, tenant_headers
from tests.integration.test_auth import Factory, _client, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import ADMIN, cf_tables  # noqa: F401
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
        self, model_key: str, *, company_id: UUID | None, audience: FieldAudience
    ) -> CustomFieldSet:
        self.calls.append({"key": model_key, "company_id": company_id})
        return CustomFieldSet(tuple(self.defs), self.marker)


@pytest.fixture
def factory(
    session_factory: Factory, iam_tables: None, mod_tables: None, cf_tables: None
) -> Factory:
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
            options=(CustomOption("a", "A", "A"), CustomOption("b", "B", "Bee")),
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
    assert cf["cf.tier"]["options"][1]["label"] == {"id": "B", "en": "Bee"}
    assert _keys(body)[-2:] == ["cf.grade", "cf.tier"]  # custom setelah field model


async def test_default_source_has_no_custom_fields(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    del app.dependency_overrides[get_custom_field_source]
    h = await _hdr(app, client, admin_engine, world, [VIEW])
    body = (await client.get(URL, headers=h)).json()
    assert not [f for f in body["fields"] if f.get("custom")]


# ------------------------------------------------------------------ sumber nyata (#192)
OWNER_SCOPE = DataScope.from_rows([], scope_all=True)


async def _define(
    admin: AsyncEngine,
    tenant: UUID,
    key: str,
    field_type: str = "text",
    *,
    model_key: str = "org.company",
    **kw: Any,
) -> UUID:
    kw.setdefault("label", {"id": f"Label {key}", "en": f"{key} label"})
    async with AsyncSession(admin) as s:
        with tenant_context(tenant, user_id=uuid7(), scope=OWNER_SCOPE):
            row = await CustomFieldService(s).create_definition(
                DefinitionCreate(model_key=model_key, field_key=key, field_type=field_type, **kw),
                permissions={FIELDS_CONFIGURE},
                audience=ADMIN,
            )
            definition_id = row.id  # sebelum commit: atribut kedaluwarsa setelahnya
            await s.commit()
            return definition_id


async def _relabel(admin: AsyncEngine, tenant: UUID, definition_id: UUID, label: str) -> None:
    async with AsyncSession(admin) as s:
        with tenant_context(tenant, user_id=uuid7(), scope=OWNER_SCOPE):
            svc = CustomFieldService(s)
            row = await svc.get_definition(definition_id, permissions={FIELDS_CONFIGURE})
            await svc.update_definition(
                definition_id,
                DefinitionUpdate(label={"id": label}),
                expected_version=row.version,
                permissions={FIELDS_CONFIGURE},
                audience=ADMIN,
            )
            await s.commit()


@pytest.fixture
def real_source(app: Any) -> None:
    del app.dependency_overrides[get_custom_field_source]


def _custom(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["key"]: f for f in body["fields"] if f.get("custom")}


async def test_real_source_maps_types_and_follows_role_visibility(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, real_source: None
) -> None:
    tenant = world.tenant_id
    seer_user, seer_email, _, seer_role = await add_member(
        admin_engine, tenant, permissions=[VIEW], scope_all=True
    )
    assert seer_role is not None
    seer = await tenant_headers(app, client, seer_user, seer_email, tenant)
    other = await _hdr(app, client, admin_engine, world, [VIEW])
    opts = [
        {"value": "a", "label": {"id": "Satu", "en": "One"}},
        {"value": "b", "label": {"id": "Dua"}},
    ]
    await _define(admin_engine, tenant, "grade", "integer", filterable=True, required=True)
    await _define(admin_engine, tenant, "tier", "choice", config={"options": opts})
    await _define(
        admin_engine, tenant, "tags", "multi_choice", config={"options": opts}, filterable=True
    )
    await _define(
        admin_engine, tenant, "parent", "relation", config={"target_model": "org.company"}
    )
    await _define(admin_engine, tenant, "doc", "file")
    await _define(admin_engine, tenant, "note", config={"max_length": 1000})
    await _define(
        admin_engine,
        tenant,
        "fee",
        "money",
        config={"currency": "IDR"},
        default_value={"amount": 5},
    )
    await _define(admin_engine, tenant, "secret", visible_role_ids=[seer_role])
    await _define(admin_engine, tenant, "locked", editable_role_ids=[seer_role])
    await _define(admin_engine, tenant, "gone", active=False)

    mine = _custom((await client.get(URL, headers=seer)).json())
    base = {"cf.grade", "cf.tier", "cf.tags", "cf.parent", "cf.note", "cf.fee"}
    assert set(mine) == base | {"cf.secret", "cf.locked"}
    assert mine["cf.grade"]["type"] == "number" and mine["cf.grade"]["required"] is True
    assert mine["cf.grade"]["filterOps"] == ["eq", "in"]
    assert mine["cf.grade"]["label"] == {"id": "Label grade", "en": "grade label"}
    assert mine["cf.tier"]["type"] == "select" and "multiple" not in mine["cf.tier"]
    assert mine["cf.tier"]["options"] == [
        {"value": "a", "label": {"id": "Satu", "en": "One"}},
        {"value": "b", "label": {"id": "Dua", "en": "Dua"}},
    ]
    assert mine["cf.tags"]["multiple"] is True and mine["cf.tags"]["filterOps"] == ["contains"]
    assert mine["cf.parent"]["type"] == "reference"
    assert mine["cf.parent"]["ref"] == {"model": "org.company", "labelField": "legal_name"}
    assert mine["cf.locked"]["readOnly"] is False
    # Kunci aditif untuk form (#231).
    assert mine["cf.grade"]["scale"] == 0 and "currency" not in mine["cf.grade"]
    assert mine["cf.locked"]["maxLength"] == 255 and "widget" not in mine["cf.locked"]
    assert (mine["cf.note"]["maxLength"], mine["cf.note"]["widget"]) == (1000, "textarea")
    fee = mine["cf.fee"]
    assert (fee["scale"], fee["currency"]) == (2, "IDR")
    assert fee["defaultValue"] == {"amount": "5.00", "currency": "IDR"}

    theirs = _custom((await client.get(URL, headers=other)).json())
    assert "cf.secret" not in theirs and "cf.doc" not in theirs and "cf.gone" not in theirs
    assert theirs["cf.locked"]["readOnly"] is True


async def test_real_source_company_override_and_etag(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, real_source: None
) -> None:
    tenant = world.tenant_id
    h = await _hdr(app, client, admin_engine, world, [VIEW])
    base = await client.get(URL, headers=h)
    etag0 = base.headers["etag"]
    assert not _custom(base.json())

    definition = await _define(admin_engine, tenant, "grade")
    first = await client.get(URL, headers={**h, "If-None-Match": etag0})
    assert first.status_code == 200 and first.headers["etag"] != etag0
    assert "cf.grade" in _custom(first.json())

    same = await client.get(URL, headers={**h, "If-None-Match": first.headers["etag"]})
    assert same.status_code == 304

    await _relabel(admin_engine, tenant, definition, "Tingkat")
    changed = await client.get(URL, headers={**h, "If-None-Match": first.headers["etag"]})
    assert changed.status_code == 200 and changed.headers["etag"] != first.headers["etag"]
    assert _custom(changed.json())["cf.grade"]["label"]["id"] == "Tingkat"


async def test_real_source_company_override_and_owner_sees_all(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, real_source: None
) -> None:
    """Definisi company menimpa definisi tenant ber-key sama hanya saat company itu aktif; Owner
    (`grants_all`) melihat field yang dibatasi role dan dapat mengubahnya."""
    tenant, branch_url = world.tenant_id, "/api/v1/meta/models/org.branch"
    h = await _hdr(app, client, admin_engine, world, ["org.branch.view"])
    await _define(admin_engine, tenant, "area", model_key="org.branch")
    await _define(
        admin_engine,
        tenant,
        "area",
        model_key="org.branch",
        company_id=world.company_x,
        label={"id": "Wilayah X"},
    )
    on_x = await client.get(branch_url, headers={**h, "X-Company-Id": str(world.company_x)})
    assert _custom(on_x.json())["cf.area"]["label"] == {"id": "Wilayah X", "en": "Wilayah X"}
    on_y = await client.get(branch_url, headers={**h, "X-Company-Id": str(world.company_y)})
    assert _custom(on_y.json())["cf.area"]["label"]["id"] == "Label area"

    nobody = uuid7()  # role yang tidak dipegang siapa pun
    await _define(admin_engine, tenant, "hidden", visible_role_ids=[nobody])
    await _define(admin_engine, tenant, "frozen", editable_role_ids=[nobody])
    member_h = await _hdr(app, client, admin_engine, world, [VIEW])
    plain = _custom((await client.get(URL, headers=member_h)).json())
    assert "cf.hidden" not in plain and plain["cf.frozen"]["readOnly"] is True
    async with admin_engine.connect() as conn:
        email = await conn.scalar(
            text("SELECT email FROM users WHERE id = :u"), {"u": world.owner_id}
        )
    owner_h = await tenant_headers(app, client, world.owner_id, email, tenant)
    owner = _custom((await client.get(URL, headers=owner_h)).json())
    assert "cf.hidden" in owner and owner["cf.frozen"]["readOnly"] is False


async def test_real_source_rejects_company_outside_scope(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, real_source: None
) -> None:
    """Review #192: company di luar scope pemanggil atau milik tenant lain → 403, tanpa label
    override company itu; tanpa company hanya definisi tenant."""
    tenant, branch_url = world.tenant_id, "/api/v1/meta/models/org.branch"
    user_id, email, *_ = await add_member(
        admin_engine, tenant, permissions=["org.branch.view"], scopes=[ScopeSpec(world.company_x)]
    )
    h = await tenant_headers(app, client, user_id, email, tenant)
    await _define(admin_engine, tenant, "area", model_key="org.branch")
    secret = {"id": "Khusus company Y"}
    y = world.company_y
    await _define(admin_engine, tenant, "area", model_key="org.branch", company_id=y, label=secret)
    await _define(admin_engine, tenant, "yonly", model_key="org.branch", company_id=y)

    outside = await client.get(branch_url, headers={**h, "X-Company-Id": str(y)})
    assert outside.status_code == 403 and "Khusus" not in outside.text
    foreign = (await build_world(admin_engine)).company_x
    assert (
        await client.get(branch_url, headers={**h, "X-Company-Id": str(foreign)})
    ).status_code == 403
    for headers in (h, {**h, "X-Company-Id": str(world.company_x)}):
        r = await client.get(branch_url, headers=headers)
        assert r.status_code == 200 and "Khusus" not in r.text
        assert set(_custom(r.json())) == {"cf.area"}


async def test_real_source_marks_personal_fields(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, real_source: None
) -> None:
    """#350: aturannya sama dengan log audit, jadi tanda di satu company berlaku di semua."""
    tenant, branch_url = world.tenant_id, "/api/v1/meta/models/org.branch"
    h = await _hdr(app, client, admin_engine, world, ["org.branch.view"])
    h = {**h, "X-Company-Id": str(world.company_x)}

    def marked(r: httpx.Response) -> set[str]:
        return {k for k, f in _custom(r.json()).items() if f.get("personal")}

    for key in ("size", "nik", "bank_pin"):
        await _define(admin_engine, tenant, key, model_key="org.branch")
    before = await client.get(branch_url, headers=h)
    assert marked(before) == {"cf.bank_pin"}  # bernama sensitif

    override = await _define(
        admin_engine,
        tenant,
        "nik",
        model_key="org.branch",
        company_id=world.company_y,
        personal=True,
    )
    after = await client.get(branch_url, headers={**h, "If-None-Match": before.headers["etag"]})
    assert after.status_code == 200  # penandanya ikut berubah, bukan 304
    assert marked(after) == {"cf.bank_pin", "cf.nik"}
    async with admin_engine.begin() as conn:  # definisi yang dihapus tetap menandai
        await conn.execute(
            text("UPDATE custom_field_definitions SET deleted_at = now() WHERE id = :id"),
            {"id": override},
        )
    assert marked(await client.get(branch_url, headers=h)) == {"cf.bank_pin", "cf.nik"}


async def test_hidden_field_changes_do_not_move_the_etag(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, real_source: None
) -> None:
    """Review #192: ETag/304 bukan oracle — field yang tidak terlihat oleh role pemanggil tidak
    mengubah penanda, saat ditambah maupun diubah."""
    tenant = world.tenant_id
    h = await _hdr(app, client, admin_engine, world, [VIEW])
    etag = (await client.get(URL, headers=h)).headers["etag"]
    hidden = await _define(
        admin_engine, tenant, "hid", visible_role_ids=[uuid7()], label={"id": "Tersembunyi"}
    )
    assert (await client.get(URL, headers={**h, "If-None-Match": etag})).status_code == 304
    await _relabel(admin_engine, tenant, hidden, "Tersembunyi 2")
    assert (await client.get(URL, headers={**h, "If-None-Match": etag})).status_code == 304
    body = await client.get(URL, headers=h)
    assert "Tersembunyi" not in body.text and body.headers["etag"] == etag


async def test_audit_panel_requires_audit_view(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    plain = await _hdr(app, client, admin_engine, world, [VIEW])
    r = await client.get(URL, headers=plain)
    assert r.json()["panels"] == [] and "audit_entity_type" not in r.json()["endpoints"]

    auditor = await _hdr(app, client, admin_engine, world, [VIEW, "core.audit.view"])
    a = await client.get(URL, headers={**auditor, "If-None-Match": r.headers["etag"]})
    assert a.status_code == 200 and a.headers["etag"] != r.headers["etag"]
    assert a.json()["panels"] == [{"key": "audit"}]
    assert a.json()["endpoints"]["audit_entity_type"] == "companies"

    async with admin_engine.connect() as conn:
        email = await conn.scalar(
            text("SELECT email FROM users WHERE id = :u"), {"u": world.owner_id}
        )
    owner = await tenant_headers(app, client, world.owner_id, email, world.tenant_id)
    assert (await client.get(URL, headers=owner)).json()["panels"] == [
        {"key": "audit"},
        {"key": "attachments", "upload": True, "delete": True},
    ]
