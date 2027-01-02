"""Registry isolasi rute produksi (`app.main`): spesifikasi + pengecualian berjustifikasi.

Menambah endpoint = wajib menambah entri di sini (atau test di `tests/test_isolation_meta.py`
gagal). Pengecualian hanya untuk rute publik/terautentikasi-tanpa-tenant/internal; rute
`require_permission` tidak bisa dikecualikan — wajib `IsolationSpec` dengan `seed`.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.adapters.storage import MemoryStorage, UrlSigner
from app.core.config import get_settings
from app.core.ids import uuid7
from app.core.modules.manifest import MenuItem, ModuleManifest
from app.core.modules.registry import ModuleRegistry
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.approval import engine_transition
from app.framework.attachments.repository import AttachmentRepository
from app.framework.attachments.service import final_key, upload_key
from app.framework.audit.recorder import record_event
from app.framework.custom_fields.service import (
    FIELDS_CONFIGURE,
    CustomFieldService,
    DefinitionCreate,
)
from app.modules.accounting.period_service import PeriodService
from app.modules.approval.permissions import (
    APPROVAL_APPROVE,
    APPROVAL_VIEW,
)
from app.modules.approval.repositories import RequestRepository
from app.modules.approval.service import ApprovalService
from app.modules.auth.controllers import get_access_token_codec
from app.modules.auth.services import AuthService
from app.modules.currency.permissions import CURRENCY_CONFIGURE, CURRENCY_VIEW
from app.modules.currency.service import CurrencyService
from app.modules.iam import invitations as iam_invitations
from app.modules.iam import services as iam_services
from app.modules.iam.services import ScopeSpec
from app.modules.notifications.models import (
    Notification,
    NotificationPreference,
    NotificationSettings,
)
from app.modules.numbering.schemas import SeriesCreate
from app.modules.numbering.service import NumberingService
from app.modules.org.schemas import (
    BranchCreate,
    CompanyCreate,
    CompanyUpdate,
    WarehouseCreate,
)
from app.modules.org.services import BranchService, CompanyService, WarehouseService
from app.modules.registry import MANIFESTS
from app.modules.views.models import SavedView
from tests.integration.iam_helpers import add_member, add_photo, new_user, tenant_session
from tests.integration.models import DOC_VIEW, ApprovalDoc, ApprovalDocRepository
from tests.isolation.generated import generated_specs
from tests.isolation.harness import Call, IsolationSpec, RouteKey, SeedEnv
from tests.isolation.journals import journal_specs

A = "/api/v1/auth"
_AUTH_USER_SCOPED = (
    "terautentikasi tanpa tenant; data dibatasi `principal.user_id` (bukan data tenant); "
    "isolasi antar-user: test_auth.test_cannot_see_or_revoke_sessions_of_other_users"
)
_PUBLIC = "publik tanpa autentikasi dan tanpa data tenant"

_SIGNED_URL = (
    "publik (hanya dev/test, #161); otorisasi lewat HMAC yang terikat kunci `t/<tenant>/...`; "
    "isolasi: test_local_storage_routes.test_signature_is_bound_to_tenant_key"
)

_SIGNUP_TOKEN = (
    "publik; dibatasi token pendaftaran sekali pakai, hanya bisa membuat tenant baru (ADR 0022); "
    "isolasi: test_signup.test_runtime_role_can_only_add_tenants"
)

_INVITE_TOKEN = (
    "tanpa keanggotaan tenant; tenant diambil dari token undangan 256 bit yang hash-nya harus ada "
    "di tenant itu (RLS); isolasi: test_iam_invitations.test_token_only_opens_its_own_tenant"
)

EXEMPT: dict[RouteKey, str] = {
    ("POST", f"{A}/login"): f"{_PUBLIC} (login; menghasilkan token)",
    ("POST", f"{A}/refresh"): f"{_PUBLIC}; dibatasi kepemilikan refresh token",
    ("POST", f"{A}/password-reset/request"): f"{_PUBLIC}; respons identik (anti-enumerasi)",
    ("POST", f"{A}/password-reset/confirm"): f"{_PUBLIC}; dibatasi token reset sekali pakai",
    ("POST", f"{A}/mfa/verify"): f"{_PUBLIC}; dibatasi tantangan MFA hasil login (ADR 0007)",
    ("POST", f"{A}/logout"): _AUTH_USER_SCOPED,
    ("GET", f"{A}/me"): _AUTH_USER_SCOPED,
    ("GET", f"{A}/me/photo"): _AUTH_USER_SCOPED,
    ("PUT", f"{A}/me/photo"): _AUTH_USER_SCOPED,
    ("DELETE", f"{A}/me/photo"): _AUTH_USER_SCOPED,
    ("PATCH", f"{A}/me"): (
        "terautentikasi tanpa tenant; hanya mengubah `principal.user_id` (tanpa parameter id); "
        "isolasi antar-user: test_auth.test_patch_me_changes_only_own_profile"
    ),
    ("GET", f"{A}/sessions"): _AUTH_USER_SCOPED,
    ("DELETE", f"{A}/sessions/{{session_id}}"): _AUTH_USER_SCOPED,
    ("POST", f"{A}/sessions/revoke-others"): (
        "terautentikasi tanpa tenant; hanya sesi `principal.user_id` (tanpa parameter); "
        "isolasi antar-user: test_auth.test_revoke_other_sessions_keeps_current_and_other_users"
    ),
    ("GET", f"{A}/mfa/status"): _AUTH_USER_SCOPED,
    ("POST", f"{A}/mfa/totp/setup"): _AUTH_USER_SCOPED,
    ("POST", f"{A}/mfa/totp/activate"): _AUTH_USER_SCOPED,
    ("POST", f"{A}/mfa/totp/disable"): _AUTH_USER_SCOPED,
    ("POST", f"{A}/mfa/recovery-codes/regenerate"): _AUTH_USER_SCOPED,
    ("GET", f"{A}/tenants"): (
        "terautentikasi tanpa tenant; hanya keanggotaan aktif milik `principal.user_id` "
        "(policy RLS `self_membership_select`); isolasi: test_tenant_token."
        "test_list_tenants_returns_only_own_active_memberships"
    ),
    ("POST", f"{A}/switch-tenant"): (
        "terautentikasi; tenant tujuan dicek ulang ke keanggotaan aktif user (respons hanya "
        "token); isolasi: test_tenant_token."
        "test_switch_tenant_denies_deactivated_member_and_inactive_tenant"
    ),
    ("POST", "/api/internal/email-outbox/dispatch"): (
        "internal (rahasia bersama, bukan principal pengguna); lintas-tenant by design: "
        "worker outbox, tanpa input tenant dari klien"
    ),
    ("GET", "/api/v1/modules/menu"): (
        "`require_member` (penanda `member`, lewat `_load_grant`; keanggotaan tenant aktif tanpa "
        "permission; menu disaring permission user); data dari RLS tenant; isolasi: "
        "integration.test_modules_api."
        "test_menu_is_tenant_scoped_and_requires_membership"
    ),
    ("POST", "/api/v1/iam/invitations/lookup"): _INVITE_TOKEN,
    ("POST", "/api/v1/iam/invitations/register"): _INVITE_TOKEN,
    ("POST", "/api/v1/iam/invitations/accept"): _INVITE_TOKEN,
    ("GET", "/api/v1/iam/signup"): f"{_PUBLIC}; hanya status buka/tutup",
    ("POST", "/api/v1/iam/signup"): f"{_PUBLIC}; respons identik (anti-enumerasi)",
    ("POST", "/api/v1/iam/signup/lookup"): _SIGNUP_TOKEN,
    ("POST", "/api/v1/iam/signup/complete"): _SIGNUP_TOKEN,
    ("PUT", "/_local-storage/{key:path}"): _SIGNED_URL,
    ("GET", "/_local-storage/{key:path}"): _SIGNED_URL,
    ("GET", "/api/v1/health"): f"{_PUBLIC}; tanpa akses data",
    ("GET", "/api/v1/health/db"): f"{_PUBLIC}; hanya `SELECT current_database()`",
}


_AUD = "/api/v1/audit"


async def _audit_row(env: SeedEnv) -> tuple[UUID, UUID]:
    """Event audit BARU di tenant A dengan entity_id unik → (entity_id, id baris)."""
    entity_id = uuid7()
    async with AsyncSession(env.admin) as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id):
            row_id = await record_event(
                session,
                "print",
                entity_type="isolation_probe",
                entity_id=entity_id,
                company_id=env.world.company_x,
            )
        await session.commit()
    return entity_id, row_id


async def _seed_audit_history(env: SeedEnv) -> Call:
    entity_id, row_id = await _audit_row(env)
    return Call(
        "GET", f"{_AUD}/records/isolation_probe/{entity_id}", ids=(str(entity_id), str(row_id))
    )


async def _seed_audit_events(env: SeedEnv) -> Call:
    entity_id, row_id = await _audit_row(env)
    return Call(
        "GET",
        f"{_AUD}/events",
        params={"entity_type": "isolation_probe", "entity_id": str(entity_id)},
        ids=(str(entity_id), str(row_id)),
    )


# ------------------------------------------------------------------- lampiran (#71, CORE-ATT)
ISO_STORAGE = MemoryStorage(UrlSigner("iso-test-secret-not-real-0123456789"))  # dipakai app uji
_ATT = "/api/v1/attachments"
_PDF = b"%PDF-1.7\n" + b"x" * 100


async def _fresh_attachment(env: SeedEnv, *, ready: bool) -> tuple[UUID, UUID]:
    """Company BARU + lampiran (pending berobjek / ready) di tenant A → (company, lampiran)."""
    company_id = await _fresh_company(env)
    attachment_id = uuid7()
    with tenant_context(env.tenant_id, user_id=env.world.owner_id):
        key, final = upload_key(attachment_id), final_key(attachment_id)
        await ISO_STORAGE.put(final if ready else key, _PDF, "application/pdf")
        async with env.factory() as session:
            await AttachmentRepository(session).create(
                {
                    "id": attachment_id,
                    "parent_model": "org.company",
                    "parent_id": company_id,
                    "storage_key": final if ready else key,
                    "filename": "a.pdf",
                    "size_bytes": len(_PDF),
                    "uploaded_by": env.world.owner_id,
                    "status": "ready" if ready else "pending",
                    "content_type": "application/pdf" if ready else None,
                    "sha256": "0" * 64 if ready else None,
                }
            )
            await session.commit()
    return company_id, attachment_id


async def _att_row(env: SeedEnv, where: str, value: UUID) -> list[str]:
    sql = f"SELECT status FROM attachments WHERE tenant_id = :t AND {where} = :v"  # noqa: S608
    async with env.admin.connect() as conn:
        return [r[0] for r in (await conn.execute(text(sql), {"t": env.tenant_id, "v": value}))]


def _att_upload_spec() -> IsolationSpec:
    parents: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        parents.append(await _fresh_company(env))
        body = {"parent_model": "org.company", "parent_id": str(parents[-1]),
                "filename": "a.pdf", "size_bytes": len(_PDF)}  # fmt: skip
        return Call("POST", f"{_ATT}/uploads", json=body)

    async def intact(env: SeedEnv) -> bool:  # serangan B tak membuat lampiran di induk A
        return await _att_row(env, "parent_id", parents[-1]) == []

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=("org.company.edit",))


def _att_confirm_spec() -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append((await _fresh_attachment(env, ready=False))[1])
        return Call("POST", f"{_ATT}/{ids[-1]}/confirm")

    async def intact(env: SeedEnv) -> bool:  # tetap pending (tak dikonfirmasi B)
        return await _att_row(env, "id", ids[-1]) == ["pending"]

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=("org.company.edit",))


def _att_list_spec() -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        company_id, att_id = await _fresh_attachment(env, ready=True)
        params = {"parent_model": "org.company", "parent_id": str(company_id)}
        return Call("GET", _ATT, params=params, ids=(str(att_id),))

    # B melihat company A sebagai tak ada → 404 (bukan daftar kosong): tak ada oracle.
    return IsolationSpec(seed=seed, extra_permissions=("org.company.view",))


def _att_download_spec() -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        _, att_id = await _fresh_attachment(env, ready=True)
        return Call("GET", f"{_ATT}/{att_id}/download-url")

    return IsolationSpec(seed=seed, extra_permissions=("org.company.view",))


def _att_delete_spec() -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append((await _fresh_attachment(env, ready=True))[1])
        return Call("DELETE", f"{_ATT}/{ids[-1]}")

    async def intact(env: SeedEnv) -> bool:  # berkas A tetap ada
        return await _att_row(env, "id", ids[-1]) == ["ready"]

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=("org.company.edit",))


SPECS: dict[RouteKey, IsolationSpec] = {
    # Audit (#9 B): read-only; tenant B hanya melihat auditnya sendiri (kosong untuk id A).
    ("GET", f"{_AUD}/records/{{entity_type}}/{{entity_id}}"): IsolationSpec(
        seed=_seed_audit_history, cross_tenant="empty"
    ),
    ("GET", f"{_AUD}/events"): IsolationSpec(seed=_seed_audit_events, cross_tenant="empty"),
    ("POST", f"{_ATT}/uploads"): _att_upload_spec(),
    ("POST", f"{_ATT}/{{attachment_id}}/confirm"): _att_confirm_spec(),
    ("DELETE", f"{_ATT}/{{attachment_id}}"): _att_delete_spec(),
    ("GET", _ATT): _att_list_spec(),
    ("GET", f"{_ATT}/{{attachment_id}}/download-url"): _att_download_spec(),
}


# ---------------------------------------------------------------------------- org (#3 B2)
_ORG = "/api/v1/org"
_V1 = {"If-Match": "1"}


def _code() -> str:
    return uuid7().hex[:12]


async def _fresh(env: SeedEnv, make: Callable[[AsyncSession], Awaitable[UUID]]) -> UUID:
    async with env.factory() as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id):
            new_id = await make(session)
            await session.commit()
            return new_id


async def _fresh_company(env: SeedEnv) -> UUID:
    async def make(s: AsyncSession) -> UUID:
        code = _code()
        return (await CompanyService(s).create(CompanyCreate(code=code, legal_name=code))).id

    return await _fresh(env, make)


async def _fresh_branch(env: SeedEnv) -> UUID:
    async def make(s: AsyncSession) -> UUID:
        data = BranchCreate(company_id=env.world.company_x, code=_code(), name="C")
        return (await BranchService(s).create(data)).id

    return await _fresh(env, make)


async def _fresh_warehouse(env: SeedEnv) -> UUID:
    async def make(s: AsyncSession) -> UUID:
        data = WarehouseCreate(company_id=env.world.company_x, code=_code(), name="G")
        return (await WarehouseService(s).create(data)).id

    return await _fresh(env, make)


async def _version(env: SeedEnv, table: str, where: str, value: object) -> int | None:
    """Versi baris di tenant A (superuser, di luar RLS); None bila tidak ada."""
    sql = f"SELECT version FROM {table} WHERE tenant_id = :t AND {where} = :v"  # noqa: S608
    async with env.admin.connect() as conn:
        return await conn.scalar(text(sql), {"t": env.tenant_id, "v": value})


def _patch_spec(
    path: str, table: str, fresh: Callable[[SeedEnv], Awaitable[UUID]], body: dict[str, object]
) -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append(await fresh(env))
        return Call("PATCH", f"{_ORG}/{path}/{ids[-1]}{'/settings' if 'settings' in body else ''}",
                    json=body, headers=_V1)  # fmt: skip

    async def intact(env: SeedEnv) -> bool:
        return await _version(env, table, "id", ids[-1]) == 1  # versi tak naik = tak tersentuh B

    return IsolationSpec(seed=seed, intact=intact)


def _delete_spec(
    path: str, table: str, fresh: Callable[[SeedEnv], Awaitable[UUID]]
) -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append(await fresh(env))
        return Call("DELETE", f"{_ORG}/{path}/{ids[-1]}", headers=_V1)

    async def intact(env: SeedEnv) -> bool:
        sql = f"SELECT deleted_at IS NULL FROM {table} WHERE tenant_id = :t AND id = :v"  # noqa: S608
        async with env.admin.connect() as conn:
            alive = await conn.scalar(text(sql), {"t": env.tenant_id, "v": ids[-1]})
        return alive is True and await _version(env, table, "id", ids[-1]) == 1

    return IsolationSpec(seed=seed, intact=intact)


def _get_spec(path: str, fresh: Callable[[SeedEnv], Awaitable[UUID]]) -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        return Call("GET", f"{_ORG}/{path}/{await fresh(env)}")

    return IsolationSpec(seed=seed)


def _list_spec(path: str, fresh: Callable[[SeedEnv], Awaitable[UUID]]) -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        return Call("GET", f"{_ORG}/{path}", ids=(str(await fresh(env)),))

    return IsolationSpec(seed=seed, cross_tenant="empty")


def _export_spec(
    path: str, menu: str, table: str, fresh: Callable[[SeedEnv], Awaitable[UUID]]
) -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        sql = f"SELECT code FROM {table} WHERE tenant_id = :t AND id = :v"  # noqa: S608
        new_id = await fresh(env)
        async with env.admin.connect() as conn:
            code = await conn.scalar(text(sql), {"t": env.tenant_id, "v": new_id})
        return Call("GET", f"{_ORG}/{path}/export?format=csv", ids=(str(code),))

    return IsolationSpec(seed=seed, cross_tenant="file", extra_permissions=(f"org.{menu}.view",))


def _template_spec(path: str) -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        return Call("GET", f"{_ORG}/{path}/import/template")

    return IsolationSpec(seed=seed, cross_tenant="self")


def _import_spec(
    path: str, menu: str, table: str, fresh: Callable[[SeedEnv], Awaitable[UUID]]
) -> IsolationSpec:
    """Berkas menyebut kode data A: B tidak menemukannya (paling jauh membuat datanya sendiri)."""
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append(await fresh(env))
        sql = f"SELECT code FROM {table} WHERE id = :i"  # noqa: S608
        async with env.admin.connect() as conn:
            code = await conn.scalar(text(sql), {"i": ids[-1]})
            company = await conn.scalar(
                text("SELECT code FROM companies WHERE id = :i"), {"i": env.world.company_x}
            )
        body = f"code,legal_name\n{code},Diubah\n"
        if menu != "company":
            body = f"company_id,code,name\n{company},{code},Diubah\n"
        return Call(
            "POST",
            f"{_ORG}/{path}/import",
            params={"dry_run": "false"},
            content=body.encode(),
            ids=(str(ids[-1]),),
        )

    async def intact(env: SeedEnv) -> bool:
        return await _version(env, table, "id", ids[-1]) == 1

    return IsolationSpec(
        seed=seed,
        cross_tenant="self",
        intact=intact,
        extra_permissions=tuple(f"org.{menu}.{a}" for a in ("view", "create", "edit")),
    )


def _post_spec(
    path: str,
    table: str,
    body: Callable[[SeedEnv, str], dict[str, object]],
    cross: str,
    own_table: str | None = None,
) -> IsolationSpec:
    codes: list[str] = []

    async def seed(env: SeedEnv) -> Call:
        codes.append(_code())
        return Call("POST", f"{_ORG}/{path}", json=body(env, codes[-1]))

    async def intact(env: SeedEnv) -> bool:  # A tidak mendapat baris dari serangan B
        return await _version(env, table, "code", codes[-1]) is None

    return IsolationSpec(seed=seed, intact=intact, cross_tenant=cross, own_table=own_table)  # type: ignore[arg-type]


SPECS.update(
    {
        **{
            ("GET", f"{_ORG}/{path}/import/template"): _template_spec(path)
            for path in ("companies", "branches", "warehouses")
        },
        ("POST", f"{_ORG}/companies/import"): _import_spec(
            "companies", "company", "companies", _fresh_company
        ),
        ("POST", f"{_ORG}/branches/import"): _import_spec(
            "branches", "branch", "branches", _fresh_branch
        ),
        ("POST", f"{_ORG}/warehouses/import"): _import_spec(
            "warehouses", "warehouse", "warehouses", _fresh_warehouse
        ),
        ("GET", f"{_ORG}/companies/export"): _export_spec(
            "companies", "company", "companies", _fresh_company
        ),
        ("GET", f"{_ORG}/branches/export"): _export_spec(
            "branches", "branch", "branches", _fresh_branch
        ),
        ("GET", f"{_ORG}/warehouses/export"): _export_spec(
            "warehouses", "warehouse", "warehouses", _fresh_warehouse
        ),
        ("GET", f"{_ORG}/companies"): _list_spec("companies", _fresh_company),
        # Rute `member`: tanpa permission pun 200 (keputusan PO, ADR 0008 §13). `extra_permissions`
        # hanya syarat harness; isi dan cakupannya diuji di tests/integration/test_org_api.py.
        ("GET", f"{_ORG}/companies/choices"): replace(
            _list_spec("companies/choices", _fresh_company),
            extra_permissions=("org.company.view",),
            no_permission_status=200,
        ),
        ("GET", f"{_ORG}/companies/{{company_id}}"): _get_spec("companies", _fresh_company),
        ("DELETE", f"{_ORG}/companies/{{company_id}}"): _delete_spec(
            "companies", "companies", _fresh_company
        ),
        ("POST", f"{_ORG}/companies"): _post_spec(
            "companies",
            "companies",
            lambda e, c: {"code": c, "legal_name": c},
            "own_tenant",
            "companies",
        ),
        ("PATCH", f"{_ORG}/companies/{{company_id}}"): _patch_spec(
            "companies", "companies", _fresh_company, {"legal_name": "Diubah"}
        ),
        ("PATCH", f"{_ORG}/companies/{{company_id}}/settings"): _patch_spec(
            "companies", "companies", _fresh_company, {"settings": {"k": 1}}
        ),
        ("GET", f"{_ORG}/branches"): _list_spec("branches", _fresh_branch),
        ("GET", f"{_ORG}/branches/{{branch_id}}"): _get_spec("branches", _fresh_branch),
        ("DELETE", f"{_ORG}/branches/{{branch_id}}"): _delete_spec(
            "branches", "branches", _fresh_branch
        ),
        ("POST", f"{_ORG}/branches"): _post_spec(
            "branches",
            "branches",
            lambda e, c: {"company_id": str(e.world.company_x), "code": c, "name": c},
            "reference_invalid",
        ),
        ("PATCH", f"{_ORG}/branches/{{branch_id}}"): _patch_spec(
            "branches", "branches", _fresh_branch, {"name": "Diubah"}
        ),
        ("GET", f"{_ORG}/warehouses"): _list_spec("warehouses", _fresh_warehouse),
        ("GET", f"{_ORG}/warehouses/{{warehouse_id}}"): _get_spec("warehouses", _fresh_warehouse),
        ("DELETE", f"{_ORG}/warehouses/{{warehouse_id}}"): _delete_spec(
            "warehouses", "warehouses", _fresh_warehouse
        ),
        ("POST", f"{_ORG}/warehouses"): _post_spec(
            "warehouses",
            "warehouses",
            lambda e, c: {"company_id": str(e.world.company_x), "code": c, "name": c},
            "reference_invalid",
        ),
        ("PATCH", f"{_ORG}/warehouses/{{warehouse_id}}"): _patch_spec(
            "warehouses", "warehouses", _fresh_warehouse, {"name": "Diubah"}
        ),
    }
)


# ---------------------------------------------------------------------- logo company (CORE-ORG-01)
_PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 32


def _logo_upload_spec() -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append(await _fresh_company(env))
        body = {"content_type": "image/png", "size": len(_PNG)}
        return Call("POST", f"{_ORG}/companies/{ids[-1]}/logo/upload-url", json=body)

    # Tenant lain ditolak 404 sebelum tiket ditulis; company-nya tetap utuh.
    async def intact(env: SeedEnv) -> bool:
        return await _version(env, "companies", "id", ids[-1]) == 1

    return IsolationSpec(seed=seed, intact=intact)


def _logo_download_spec() -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        company_id = await _fresh_company(env)
        scope = DataScope(all=True)
        with tenant_context(env.tenant_id, user_id=env.world.owner_id, scope=scope):
            key = f"t/{env.tenant_id}/logos/{company_id}/{uuid7()}.png"
            await ISO_STORAGE.put(key, _PNG, "image/png")
            async with env.factory() as session:
                service = CompanyService(session, lambda: ISO_STORAGE)
                await service.update(company_id, CompanyUpdate(logo_key=key), expected_version=1)
                await session.commit()
        return Call("GET", f"{_ORG}/companies/{company_id}/logo/download-url")

    return IsolationSpec(seed=seed)


SPECS.update(
    {
        ("POST", f"{_ORG}/companies/{{company_id}}/logo/upload-url"): _logo_upload_spec(),
        ("GET", f"{_ORG}/companies/{{company_id}}/logo/download-url"): _logo_download_spec(),
    }
)


# ---------------------------------------------------------------------------- modules (#8 B)
_MOD = "/api/v1/modules"
ISO_MODULE = "isodemo"
# Semua modul bawaan core (tak bisa diubah) → registry uji menambah satu modul non-core agar PUT
# punya jalur sukses; di-override ke app via `get_module_registry` (integration/test_isolation).
ISO_REGISTRY = ModuleRegistry(
    [
        *MANIFESTS,
        ModuleManifest(
            key=ISO_MODULE,
            name="module.isodemo",
            version="1",
            icon="box",
            menu=(
                MenuItem(
                    key="isodemo.home",
                    label="menu.isodemo",
                    order=1,
                    route="/isodemo",
                    permission="org.company.view",
                ),
            ),
        ),
    ],
    is_view_permission=lambda c: c.endswith(".view"),
)


async def _module_rows(env: SeedEnv) -> int:
    sql = "SELECT count(*) FROM tenant_modules WHERE tenant_id = :t AND module_key = :k"
    async with env.admin.connect() as conn:
        return int(await conn.scalar(text(sql), {"t": env.tenant_id, "k": ISO_MODULE}) or 0)


async def _list_modules_seed(env: SeedEnv) -> Call:
    # Katalog modul global (bukan data tenant); status aktif dari tenant_modules (RLS). Header
    # company tenant A dari tenant B ditolak sebelum data apa pun dibaca.
    return Call("GET", _MOD, headers={"X-Company-Id": str(env.world.company_x)})


async def _put_modules_seed(env: SeedEnv) -> Call:
    # Nonaktifkan di company A (tak butuh tenant aktif): B merujuk company A → 403 (tanpa oracle).
    return Call(
        "PUT",
        f"{_MOD}/{ISO_MODULE}/enabled",
        json={"enabled": False, "company_id": str(env.world.company_x)},
    )


async def _no_module_rows(env: SeedEnv) -> bool:
    return await _module_rows(env) == 0  # serangan B tak menulis baris di tenant A


SPECS.update(
    {
        ("GET", _MOD): IsolationSpec(seed=_list_modules_seed, cross_tenant="denied"),
        ("PUT", f"{_MOD}/{{module_code}}/enabled"): IsolationSpec(
            seed=_put_modules_seed, intact=_no_module_rows, cross_tenant="denied"
        ),
    }
)


# ------------------------------------------------------------------ notifikasi (#17, ADR 0017)
# Rute notifikasi hanya bekerja atas data milik pemanggil sendiri. Seed kontrol (`env.user_id`
# terisi) membuat data milik pemanggil kontrol; seed serangan membuat data milik user lain di
# tenant A, dan `intact` membuktikan data itu tak tersentuh panggilan member tenant B maupun
# anggota lain di tenant A. Setiap anggota boleh memakainya tanpa izin (#377, ADR 0017 §3).
_NTF = "/api/v1/notifications"
_EVENT = "system.announcement"
_MARK_TZ = "Pacific/Auckland"


class _Attack:
    """Data yang dibuat seed serangan terakhir (dibaca `intact`)."""

    def __init__(self) -> None:
        self.user_id: UUID | None = None
        self.ids: list[UUID] = []


async def _owner(env: SeedEnv, attack: _Attack) -> UUID:
    if env.user_id is not None:
        return env.user_id
    attack.user_id = (await new_user(env.admin))[0]
    attack.ids = []
    return attack.user_id


async def _seed_notifications(env: SeedEnv, attack: _Attack, count: int) -> list[UUID]:
    user_id = await _owner(env, attack)
    async with tenant_session(env.admin, env.tenant_id) as session:
        rows = [
            Notification(user_id=user_id, event_type=_EVENT, payload={"title": "T", "message": "M"})
            for _ in range(count)
        ]
        session.add_all(rows)
        await session.flush()
        ids = [r.id for r in rows]
        await session.commit()
    if env.user_id is None:
        attack.ids = ids
    return ids


def _unread_intact(attack: _Attack) -> Callable[[SeedEnv], Awaitable[bool]]:
    async def intact(env: SeedEnv) -> bool:
        async with tenant_session(env.admin, env.tenant_id) as session:
            read = await session.scalar(
                sa.select(sa.func.count())
                .select_from(Notification)
                .where(Notification.id.in_(attack.ids), Notification.read_at.is_not(None))
            )
        return read == 0

    return intact


def _ntf_list() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        ids = await _seed_notifications(env, attack, 2)
        return Call("GET", _NTF, ids=tuple(str(i) for i in ids))

    return IsolationSpec(seed=seed, no_permission_status=200, cross_tenant="empty")


def _ntf_unread_count() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_notifications(env, attack, 2)
        return Call("GET", f"{_NTF}/unread-count", ids=('"count":2',))

    return IsolationSpec(seed=seed, no_permission_status=200, cross_tenant="empty")


def _ntf_read_all() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_notifications(env, attack, 2)
        return Call("POST", f"{_NTF}/read-all")

    return IsolationSpec(
        seed=seed, no_permission_status=200, cross_tenant="self", intact=_unread_intact(attack)
    )


def _ntf_read_one() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        ids = await _seed_notifications(env, attack, 1)
        return Call("POST", f"{_NTF}/{ids[0]}/read")

    return IsolationSpec(
        seed=seed,
        cross_tenant="not_found",
        no_permission_status=404,  # notifikasi milik anggota lain di tenant yang sama
        intact=_unread_intact(attack),
    )


async def _seed_email_off(env: SeedEnv, attack: _Attack) -> UUID:
    user_id = await _owner(env, attack)
    async with tenant_session(env.admin, env.tenant_id) as session:
        session.add(
            NotificationPreference(
                user_id=user_id, event_type=_EVENT, channel="email", enabled=False
            )
        )
        await session.commit()
    return user_id


def _ntf_get_preferences() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_email_off(env, attack)
        # Default email aktif; hanya kontrol (email dimatikan) yang memuat `"email":false`.
        return Call("GET", f"{_NTF}/preferences", ids=('"email":false',))

    return IsolationSpec(seed=seed, no_permission_status=200, cross_tenant="empty")


def _ntf_put_preferences() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_email_off(env, attack)
        body = {"items": [{"event_type": _EVENT, "in_app": True, "email": True}]}
        return Call("PUT", f"{_NTF}/preferences", json=body)

    async def intact(env: SeedEnv) -> bool:
        async with tenant_session(env.admin, env.tenant_id) as session:
            enabled = await session.scalar(
                sa.select(NotificationPreference.enabled).where(
                    NotificationPreference.user_id == attack.user_id,
                    NotificationPreference.channel == "email",
                )
            )
        return enabled is False

    return IsolationSpec(seed=seed, no_permission_status=200, cross_tenant="self", intact=intact)


async def _seed_quiet(env: SeedEnv, attack: _Attack) -> None:
    user_id = await _owner(env, attack)
    async with tenant_session(env.admin, env.tenant_id) as session:
        session.add(
            NotificationSettings(
                user_id=user_id, quiet_start=time(22), quiet_end=time(6), timezone=_MARK_TZ
            )
        )
        await session.commit()


def _ntf_get_quiet() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_quiet(env, attack)
        return Call("GET", f"{_NTF}/quiet-hours", ids=(_MARK_TZ,))

    return IsolationSpec(seed=seed, no_permission_status=200, cross_tenant="empty")


def _ntf_put_quiet() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_quiet(env, attack)
        body = {"start": "23:00", "end": "05:00", "timezone": "Asia/Tokyo"}
        return Call("PUT", f"{_NTF}/quiet-hours", json=body)

    async def intact(env: SeedEnv) -> bool:
        async with tenant_session(env.admin, env.tenant_id) as session:
            tz = await session.scalar(
                sa.select(NotificationSettings.timezone).where(
                    NotificationSettings.user_id == attack.user_id
                )
            )
        return tz == _MARK_TZ

    return IsolationSpec(seed=seed, no_permission_status=200, cross_tenant="self", intact=intact)


SPECS.update(
    {
        ("GET", _NTF): _ntf_list(),
        ("GET", f"{_NTF}/unread-count"): _ntf_unread_count(),
        ("POST", f"{_NTF}/read-all"): _ntf_read_all(),
        ("POST", f"{_NTF}/{{notification_id}}/read"): _ntf_read_one(),
        ("GET", f"{_NTF}/preferences"): _ntf_get_preferences(),
        ("PUT", f"{_NTF}/preferences"): _ntf_put_preferences(),
        ("GET", f"{_NTF}/quiet-hours"): _ntf_get_quiet(),
        ("PUT", f"{_NTF}/quiet-hours"): _ntf_put_quiet(),
    }
)


# ------------------------------------------------------------------ mata uang & kurs (#18)
_CUR = "/api/v1/currency"
_CUR_PERMS = frozenset({CURRENCY_VIEW, CURRENCY_CONFIGURE})


def _fresh_day() -> date:
    return date(2000, 1, 1) + timedelta(days=uuid7().int % 20_000)


async def _seed_rate(env: SeedEnv, day: date, rate: str = "16000") -> UUID:
    async with env.factory() as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id, scope=DataScope(all=True)):
            row = await CurrencyService(session).set_rate(
                "USD", "IDR", day, rate, permissions=_CUR_PERMS
            )
            await session.commit()
            return row.id


async def _currencies_seed(env: SeedEnv) -> Call:
    # Katalog mata uang GLOBAL (bukan data tenant): tenant B melihat isi yang sama, tanpa data A.
    return Call("GET", f"{_CUR}/currencies")


async def _rates_list_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_CUR}/rates", ids=(str(await _seed_rate(env, _fresh_day())),))


def _rates_put_spec() -> IsolationSpec:
    state: list[tuple[date, UUID]] = []

    async def seed(env: SeedEnv) -> Call:
        day = _fresh_day()
        state.append((day, await _seed_rate(env, day, "16000")))
        body = {"from_currency": "USD", "to_currency": "IDR", "rate_date": day.isoformat(),
                "rate": "99999"}  # fmt: skip
        return Call("PUT", f"{_CUR}/rates", json=body)

    async def intact(env: SeedEnv) -> bool:
        sql = "SELECT version, rate FROM exchange_rates WHERE tenant_id = :t AND id = :i"
        async with env.admin.connect() as conn:
            row = (await conn.execute(text(sql), {"t": env.tenant_id, "i": state[-1][1]})).one()
        return bool(row.version == 1 and str(row.rate).startswith("16000"))

    return IsolationSpec(
        seed=seed, intact=intact, cross_tenant="own_tenant", own_table="exchange_rates"
    )


async def _rates_lookup_seed(env: SeedEnv) -> Call:
    day = _fresh_day()
    await _seed_rate(env, day)
    return Call("GET", f"{_CUR}/rates/lookup",
                params={"from": "USD", "to": "IDR", "on_date": day.isoformat()})  # fmt: skip


async def _catalog_intact(env: SeedEnv) -> bool:
    async with env.admin.connect() as conn:  # katalog global tak berubah oleh panggilan tenant B
        return bool(await conn.scalar(text("SELECT active FROM currencies WHERE code = 'USD'")))


SPECS.update(
    {
        ("GET", f"{_CUR}/currencies"): IsolationSpec(
            seed=_currencies_seed, cross_tenant="self", intact=_catalog_intact
        ),
        ("GET", f"{_CUR}/rates"): IsolationSpec(seed=_rates_list_seed, cross_tenant="empty"),
        ("PUT", f"{_CUR}/rates"): _rates_put_spec(),
        # Tenant B tak punya kurs pada tanggal itu → 422 `currency.rate_not_found` (bukan data A).
        ("GET", f"{_CUR}/rates/lookup"): IsolationSpec(
            seed=_rates_lookup_seed, cross_tenant="reference_invalid"
        ),
    }
)


# ------------------------------------------------------------------ Recycle Bin (#21)
_REC = "/api/v1/recycle-bin"


class _Deleted:
    """Company terhapus yang dibuat seed serangan terakhir (dibaca `intact`)."""

    def __init__(self) -> None:
        self.id: UUID | None = None


async def _seed_deleted_company(env: SeedEnv, holder: _Deleted) -> UUID:
    async with env.factory() as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id, scope=DataScope(all=True)):
            service = CompanyService(session)
            company = await service.create(
                CompanyCreate(code=f"RB{uuid7().hex[:10]}", legal_name="PT Recycle")
            )
            await service.soft_delete(company.id, expected_version=company.version)
            await session.commit()
            if env.user_id is None:
                holder.id = company.id
            return company.id


async def _company_state(env: SeedEnv, holder: _Deleted) -> tuple[bool, bool]:
    """(baris masih ada, masih terhapus) untuk company seed serangan."""
    async with env.admin.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT deleted_at IS NOT NULL FROM companies WHERE id = :i"),
                {"i": holder.id},
            )
        ).first()
    return (row is not None, bool(row and row[0]))


def _rec_list() -> IsolationSpec:
    holder = _Deleted()

    async def seed(env: SeedEnv) -> Call:
        company_id = await _seed_deleted_company(env, holder)
        return Call("GET", _REC, ids=(str(company_id),))

    return IsolationSpec(seed=seed, cross_tenant="empty", extra_permissions=("org.company.view",))


def _rec_restore() -> IsolationSpec:
    holder = _Deleted()

    async def seed(env: SeedEnv) -> Call:
        company_id = await _seed_deleted_company(env, holder)
        return Call("POST", f"{_REC}/companies/{company_id}/restore")

    async def intact(env: SeedEnv) -> bool:
        return await _company_state(env, holder) == (True, True)

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=("org.company.delete",))


def _rec_purge() -> IsolationSpec:
    holder = _Deleted()

    async def seed(env: SeedEnv) -> Call:
        company_id = await _seed_deleted_company(env, holder)
        return Call("DELETE", f"{_REC}/companies/{company_id}")

    async def intact(env: SeedEnv) -> bool:
        return await _company_state(env, holder) == (True, True)

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=("org.company.delete",))


SPECS.update(
    {
        ("GET", _REC): _rec_list(),
        ("POST", f"{_REC}/{{model}}/{{record_id}}/restore"): _rec_restore(),
        ("DELETE", f"{_REC}/{{model}}/{{record_id}}"): _rec_purge(),
    }
)


# ------------------------------------------------------------------ approval (#16, B1)
_APR = "/api/v1/approval"
_APR_DOC = "test.approval_doc"
_apr_level_no = iter(range(2, 10_000))


@asynccontextmanager
async def _apr_session(env: SeedEnv) -> AsyncIterator[AsyncSession]:
    async with env.factory() as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id, scope=DataScope(all=True)):
            yield session


async def _membership_of(env: SeedEnv, user_id: UUID) -> UUID:
    async with env.admin.connect() as conn:
        row = await conn.execute(
            text("SELECT id FROM iam_memberships WHERE user_id = :u AND tenant_id = :t"),
            {"u": user_id, "t": env.tenant_id},
        )
        return UUID(str(row.scalar_one()))


async def _apr_flow(env: SeedEnv) -> UUID:
    """Flow `test.approval_doc` terbit milik tenant A (idempoten; approver level = owner)."""
    async with _apr_session(env) as session:
        svc = ApprovalService(session)
        for flow in await svc.flows.candidates(_APR_DOC, None):
            return flow.id
        flow = await svc.create_flow(_APR_DOC, "Iso")
        draft = await svc.create_draft_version(flow.id)
        route = await svc.add_route(draft.id, name="Default", priority=99)
        await svc.add_level(
            route.id,
            level_no=1,
            name="L1",
            approver_type="user",
            membership_id=await _membership_of(env, env.world.owner_id),
        )
        await svc.publish(draft.id)
        await session.commit()
        return flow.id


async def _apr_draft(env: SeedEnv) -> tuple[UUID, UUID]:
    """(flow_id, draf versi) milik tenant A; draf = salinan versi terbit (valid untuk publish)."""
    flow_id = await _apr_flow(env)
    async with _apr_session(env) as session:
        draft = await ApprovalService(session).create_draft_version(flow_id)
        await session.commit()
        return flow_id, draft.id


async def _apr_count(env: SeedEnv, sql: str, **params: object) -> int:
    async with env.admin.connect() as conn:
        return int(await conn.scalar(text(sql), {"t": env.tenant_id, **params}) or 0)


async def _apr_counts(env: SeedEnv) -> tuple[int, int, int]:
    tables = ("approval_flow_versions", "approval_flow_routes", "approval_flow_levels")
    counts = [  # `version` naik setiap diubah: jumlahnya mendeteksi tambah, ubah, dan hapus
        await _apr_count(
            env,
            f"SELECT sum(version) FROM {t} WHERE tenant_id = :t AND deleted_at IS NULL",  # noqa: S608
        )
        for t in tables
    ]
    return counts[0], counts[1], counts[2]


async def _apr_request(env: SeedEnv, *, submitter_is_caller: bool = False) -> tuple[UUID, UUID]:
    """(request_id, document_id) `pending` level 1 di tenant A.

    Seed kontrol (`env.user_id`): pemanggil = approver level 1 (atau pengaju bila
    `submitter_is_caller`); seed serangan: approver/pengaju = owner.
    """
    flow_id = await _apr_flow(env)
    owner = env.world.owner_id
    caller = env.user_id or owner
    submitter = caller if submitter_is_caller else owner
    approver_member = await _membership_of(env, caller)
    async with _apr_session(env) as session:
        svc = ApprovalService(session)
        tree = await svc.flow_tree(flow_id)
        version = next(v for v in tree.versions if v.version.status == "published")
        doc = await ApprovalDocRepository(session).create(
            {
                "number": f"PO-{uuid7().hex[:6]}",
                "company_id": env.world.company_x,
                "total_amount": 1,
            }
        )
        request = await RequestRepository(session).create(
            {
                "document_type": _APR_DOC,
                "document_id": doc.id,
                "company_id": env.world.company_x,
                "flow_version_id": version.version.id,
                "route_id": version.routes[0].route.id,
                "status": "pending",
                "current_level": 1,
                "level_count": 1,
                "submitted_by": submitter,
                "submitted_at": datetime.now(UTC),
                "context_snapshot": {},
                "route_snapshot": [
                    {
                        "level_no": 1,
                        "name": "L1",
                        "approver_type": "user",
                        "membership_id": str(approver_member),
                        "role_id": None,
                        "ref": None,
                    }
                ],
            }
        )
        row = await session.get(ApprovalDoc, doc.id)
        assert row is not None
        with engine_transition():
            row.approval_status = "pending"
            await session.flush()
        await session.commit()
        return request.id, doc.id


async def _apr_pending(env: SeedEnv, request_id: UUID) -> bool:
    return (
        await _apr_count(
            env,
            "SELECT count(*) FROM approval_requests WHERE tenant_id = :t AND id = :i "
            "AND status = 'pending' AND current_level = 1 AND decided_at IS NULL",
            i=request_id,
        )
        == 1
    )


def _apr_request_spec(
    method: str,
    suffix: str,
    body: dict[str, object] | None,
    perm: str,
    *,
    submitter_is_caller: bool = False,
) -> IsolationSpec:
    """Rute mutasi atas request: seed pending baru; `intact` = request A tetap pending."""
    seeded: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        request_id, _ = await _apr_request(env, submitter_is_caller=submitter_is_caller)
        if env.user_id is None:
            seeded.append(request_id)
        return Call(method, f"{_APR}/requests/{request_id}{suffix}", json=body)

    async def intact(env: SeedEnv) -> bool:
        return await _apr_pending(env, seeded[-1])

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=(perm,))


def _apr_flows_post() -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        return Call("POST", f"{_APR}/flows", json={"document_type": _APR_DOC, "name": "Baru"})

    async def intact(env: SeedEnv) -> bool:  # tenant B membuat flow di tenant B, bukan A
        return (
            await _apr_count(env, "SELECT count(*) FROM approval_flows WHERE tenant_id = :t") == 0
        )

    return IsolationSpec(
        seed=seed, intact=intact, cross_tenant="own_tenant", own_table="approval_flows"
    )


def _apr_draft_spec(method: str, kind: str) -> IsolationSpec:
    """versions/routes/levels/publish: target = draf tenant A; `intact` = tak ada perubahan."""
    state: list[tuple[UUID, UUID, tuple[int, int, int]]] = []

    async def seed(env: SeedEnv) -> Call:
        flow_id, draft_id = await _apr_draft(env)
        if env.user_id is None:
            state.append((flow_id, draft_id, await _apr_counts(env)))
        if kind == "versions":
            return Call(method, f"{_APR}/flows/{flow_id}/versions")
        if kind == "routes":
            condition = {"field": "amount", "op": "gt", "value": "1"}
            body = {"name": "R", "priority": 100 + next(_apr_level_no), "condition": condition}
            return Call(method, f"{_APR}/versions/{draft_id}/routes", json=body)
        if kind == "levels":
            async with _apr_session(env) as session:
                route = (await ApprovalService(session).routes.for_version(draft_id))[0]
            body = {
                "level_no": next(_apr_level_no) % 48 + 2,
                "name": "X",
                "approver_type": "user",
                "membership_id": str(await _membership_of(env, env.world.owner_id)),
            }
            return Call(method, f"{_APR}/routes/{route.id}/levels", json=body)
        if kind in ("route", "level"):
            async with _apr_session(env) as session:
                svc = ApprovalService(session)
                row_id = (await svc.routes.for_version(draft_id))[0].id
                if kind == "level":
                    row_id = (await svc.levels.for_route(row_id))[0].id
            patch = {"name": "Baru"} if method == "PATCH" else None
            return Call(method, f"{_APR}/{kind}s/{row_id}", json=patch, headers=_V1)
        return Call(method, f"{_APR}/versions/{draft_id}/publish")

    async def intact(env: SeedEnv) -> bool:
        _, draft_id, baseline = state[-1]
        status = await _apr_count(
            env,
            "SELECT count(*) FROM approval_flow_versions "
            "WHERE tenant_id = :t AND id = :d AND status = 'draft'",
            d=draft_id,
        )
        return status == 1 and await _apr_counts(env) == baseline

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=())


async def _apr_flows_list(env: SeedEnv) -> Call:
    return Call("GET", f"{_APR}/flows", ids=(str(await _apr_flow(env)),))


async def _apr_flow_get(env: SeedEnv) -> Call:
    return Call("GET", f"{_APR}/flows/{await _apr_flow(env)}")


async def _apr_inbox(env: SeedEnv) -> Call:
    request_id, _ = await _apr_request(env)
    return Call("GET", f"{_APR}/inbox", ids=(str(request_id),))


async def _apr_pending_list(env: SeedEnv) -> Call:
    request_id, _ = await _apr_request(env)
    return Call("GET", f"{_APR}/requests", ids=(str(request_id),))


async def _apr_request_get(env: SeedEnv) -> Call:
    request_id, _ = await _apr_request(env)
    return Call("GET", f"{_APR}/requests/{request_id}")


async def _apr_history(env: SeedEnv) -> Call:
    _, doc_id = await _apr_request(env)
    return Call(
        "GET", f"{_APR}/history", params={"document_type": _APR_DOC, "document_id": str(doc_id)}
    )


async def _apr_document_types(env: SeedEnv) -> Call:
    return Call("GET", f"{_APR}/document-types")


_RSN = {"expected_level": 1, "reason": "alasan uji"}
SPECS.update(
    {
        ("GET", f"{_APR}/flows"): IsolationSpec(seed=_apr_flows_list, cross_tenant="empty"),
        ("POST", f"{_APR}/flows"): _apr_flows_post(),
        ("GET", f"{_APR}/flows/{{flow_id}}"): IsolationSpec(seed=_apr_flow_get),
        ("POST", f"{_APR}/flows/{{flow_id}}/versions"): _apr_draft_spec("POST", "versions"),
        ("POST", f"{_APR}/versions/{{version_id}}/routes"): _apr_draft_spec("POST", "routes"),
        ("POST", f"{_APR}/routes/{{route_id}}/levels"): _apr_draft_spec("POST", "levels"),
        ("PATCH", f"{_APR}/routes/{{route_id}}"): _apr_draft_spec("PATCH", "route"),
        ("DELETE", f"{_APR}/routes/{{route_id}}"): _apr_draft_spec("DELETE", "route"),
        ("PATCH", f"{_APR}/levels/{{level_id}}"): _apr_draft_spec("PATCH", "level"),
        ("DELETE", f"{_APR}/levels/{{level_id}}"): _apr_draft_spec("DELETE", "level"),
        ("POST", f"{_APR}/versions/{{version_id}}/publish"): _apr_draft_spec("POST", "publish"),
        ("GET", f"{_APR}/inbox"): IsolationSpec(seed=_apr_inbox, cross_tenant="empty"),
        ("GET", f"{_APR}/requests"): IsolationSpec(seed=_apr_pending_list, cross_tenant="empty"),
        ("GET", f"{_APR}/requests/{{request_id}}"): IsolationSpec(seed=_apr_request_get),
        ("POST", f"{_APR}/requests/{{request_id}}/approve"): _apr_request_spec(
            "POST", "/approve", {"expected_level": 1}, APPROVAL_APPROVE
        ),
        ("POST", f"{_APR}/requests/{{request_id}}/reject"): _apr_request_spec(
            "POST", "/reject", _RSN, APPROVAL_APPROVE
        ),
        ("POST", f"{_APR}/requests/{{request_id}}/return"): _apr_request_spec(
            "POST", "/return", _RSN, APPROVAL_APPROVE
        ),
        ("POST", f"{_APR}/requests/{{request_id}}/comment"): _apr_request_spec(
            "POST", "/comment", {"text": "catatan"}, APPROVAL_VIEW, submitter_is_caller=True
        ),
        ("POST", f"{_APR}/requests/{{request_id}}/cancel"): _apr_request_spec(
            "POST", "/cancel", None, APPROVAL_VIEW, submitter_is_caller=True
        ),
        ("GET", f"{_APR}/history"): IsolationSpec(seed=_apr_history, extra_permissions=(DOC_VIEW,)),
        # Daftar tetap dari registry kode, tanpa baca data tenant.
        ("GET", f"{_APR}/document-types"): IsolationSpec(
            seed=_apr_document_types, cross_tenant="self"
        ),
    }
)


# ------------------------------------------------------------------ metadata model (UI-META-2)
class _FieldOwner:
    """Audiens field kustom setara Owner."""

    role_ids: frozenset[UUID] = frozenset()
    grants_all = True


async def _meta_seed(env: SeedEnv) -> Call:
    """Field kustom BARU di tenant A (#192): kontrol A wajib melihat `cf.<key>`, tenant B tidak."""
    key = f"iso{_code()}"
    with tenant_context(env.tenant_id, user_id=env.world.owner_id, scope=DataScope(all=True)):
        async with env.factory() as session:
            await CustomFieldService(session).create_definition(
                DefinitionCreate(
                    model_key="org.company",
                    field_key=key,
                    field_type="text",
                    label={"id": key, "en": key},
                ),
                permissions={FIELDS_CONFIGURE},
                audience=_FieldOwner(),
            )
            await session.commit()
    return Call("GET", "/api/v1/meta/models/org.company", ids=(f"cf.{key}",))


# ------------------------------------------------------------------ field kustom (#318)
_FIELDS = "/api/v1/fields"
_FIELD_MODEL = ("org.branch.view",)  # definisi hanya untuk jenis data yang boleh dilihat


async def _fresh_field(env: SeedEnv) -> UUID:
    data = DefinitionCreate(
        model_key="org.branch",
        field_key=f"iso{_code().lower()}",
        field_type="text",
        label={"id": "Isolasi"},
        company_id=env.world.company_x,
    )
    with tenant_context(env.tenant_id, user_id=env.world.owner_id, scope=DataScope(all=True)):
        async with env.factory() as session:
            row = await CustomFieldService(session).create_definition(
                data, permissions={FIELDS_CONFIGURE}, audience=_FieldOwner()
            )
            field_id = row.id
            await session.commit()
    return field_id


async def _field_models_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_FIELDS}/models")


async def _field_list_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_FIELDS}/definitions", ids=(str(await _fresh_field(env)),))


async def _field_get_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_FIELDS}/definitions/{await _fresh_field(env)}")


async def _field_usage_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_FIELDS}/definitions/{await _fresh_field(env)}/usage")


def _field_write_spec(method: str, body: dict[str, object] | None) -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append(await _fresh_field(env))
        return Call(method, f"{_FIELDS}/definitions/{ids[-1]}", json=body, headers=_V1)

    async def intact(env: SeedEnv) -> bool:
        return await _version(env, "custom_field_definitions", "id", ids[-1]) == 1

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=_FIELD_MODEL)


def _field_post_spec() -> IsolationSpec:
    keys: list[str] = []

    async def seed(env: SeedEnv) -> Call:
        keys.append(f"iso{_code().lower()}")
        body = {
            "model_key": "org.branch", "field_key": keys[-1], "field_type": "text",
            "label": {"id": "Isolasi"}, "company_id": str(env.world.company_x),
        }  # fmt: skip
        return Call("POST", f"{_FIELDS}/definitions", json=body)

    async def intact(env: SeedEnv) -> bool:
        return await _version(env, "custom_field_definitions", "field_key", keys[-1]) is None

    return IsolationSpec(
        seed=seed, intact=intact, cross_tenant="reference_invalid", extra_permissions=_FIELD_MODEL
    )


SPECS.update(
    {
        # Daftar tetap dari registry kode, disaring izin dan modul aktif pemanggil sendiri.
        ("GET", f"{_FIELDS}/models"): IsolationSpec(seed=_field_models_seed, cross_tenant="self"),
        ("GET", f"{_FIELDS}/definitions"): IsolationSpec(
            seed=_field_list_seed, cross_tenant="empty", extra_permissions=_FIELD_MODEL
        ),
        ("GET", f"{_FIELDS}/definitions/{{definition_id}}"): IsolationSpec(
            seed=_field_get_seed, extra_permissions=_FIELD_MODEL
        ),
        ("GET", f"{_FIELDS}/definitions/{{definition_id}}/usage"): IsolationSpec(
            seed=_field_usage_seed, extra_permissions=_FIELD_MODEL
        ),
        ("POST", f"{_FIELDS}/definitions"): _field_post_spec(),
        ("PATCH", f"{_FIELDS}/definitions/{{definition_id}}"): _field_write_spec(
            "PATCH", {"required": True}
        ),
        ("DELETE", f"{_FIELDS}/definitions/{{definition_id}}"): _field_write_spec("DELETE", None),
    }
)


# ------------------------------------------------------------------ paket & pemakaian (#169)
def _plan_spec() -> IsolationSpec:
    marker = "424242"  # override unik milik tenant A; tak boleh muncul di respons B
    row_sql = (
        "SELECT plan_code || status || overrides::text || version FROM tenant_plans "
        "WHERE tenant_id = :t"
    )
    seeded: list[str] = []

    async def state(env: SeedEnv) -> str:
        async with env.admin.connect() as conn:
            return str(await conn.scalar(text(row_sql), {"t": env.tenant_id}))

    async def seed(env: SeedEnv) -> Call:
        async with env.admin.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO tenant_plans (tenant_id, plan_code, status, overrides) "
                    "VALUES (:t, 'business', 'active', CAST(:o AS jsonb)) "
                    # Timpa baris yang mungkin sudah ada agar marker pasti tersimpan.
                    "ON CONFLICT (tenant_id) DO UPDATE SET plan_code = excluded.plan_code, "
                    "status = excluded.status, overrides = excluded.overrides"
                ),
                {"t": env.tenant_id, "o": f'{{"max_users": {marker}}}'},
            )
        seeded.append(await state(env))
        assert marker in seeded[-1], "override marker tenant A tidak tersimpan"
        return Call("GET", "/api/v1/tenant/plan", ids=(marker,))

    async def intact(env: SeedEnv) -> bool:
        return await state(env) == seeded[-1]

    # "empty": kontrol A wajib memuat marker (kontrol positif), respons B tidak boleh.
    return IsolationSpec(seed=seed, intact=intact, cross_tenant="empty")


SPECS[("GET", "/api/v1/tenant/plan")] = _plan_spec()


# ------------------------------------------------------------------ penomoran (CORE-SEQ-01)
_NUM = "/api/v1/numbering"


def _series_body(env: SeedEnv, **extra: object) -> dict[str, object]:
    return {"company_id": str(env.world.company_x), "doc_type": f"iso.d{_code()}",
            "pattern": "N/{SEQ:4}", **extra}  # fmt: skip


async def _fresh_series(env: SeedEnv) -> UUID:
    async def make(s: AsyncSession) -> UUID:
        data = SeriesCreate.model_validate(_series_body(env))
        return (await NumberingService(s).create_series(data)).id

    return await _fresh(env, make)


async def _series_list_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_NUM}/series", ids=(str(await _fresh_series(env)),))


async def _doc_types_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_NUM}/doc-types")


async def _series_get_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_NUM}/series/{await _fresh_series(env)}")


def _series_patch_spec() -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append(await _fresh_series(env))
        return Call("PATCH", f"{_NUM}/series/{ids[-1]}", json={"active": False}, headers=_V1)

    async def intact(env: SeedEnv) -> bool:
        return await _version(env, "number_series", "id", ids[-1]) == 1

    return IsolationSpec(seed=seed, intact=intact)


def _series_post_spec() -> IsolationSpec:
    doc_types: list[object] = []

    async def seed(env: SeedEnv) -> Call:
        body = _series_body(env)
        doc_types.append(body["doc_type"])
        return Call("POST", f"{_NUM}/series", json=body)

    async def intact(env: SeedEnv) -> bool:
        return await _version(env, "number_series", "doc_type", doc_types[-1]) is None

    return IsolationSpec(seed=seed, intact=intact, cross_tenant="reference_invalid")


def _account_template_spec() -> IsolationSpec:
    companies: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        companies.append(await _fresh_company(env))
        body = {"company_id": str(companies[-1]), "template": "service"}
        return Call("POST", "/api/v1/accounting/account-templates", json=body)

    async def intact(env: SeedEnv) -> bool:
        return await _version(env, "accounting_accounts", "company_id", companies[-1]) is None

    return IsolationSpec(seed=seed, intact=intact, cross_tenant="reference_invalid")


LOCKED = date(2026, 6, 30)


def _periods_spec(action: str) -> IsolationSpec:
    """Kunci periode milik perusahaan baru; `reopen` membutuhkan periode yang sudah ditutup."""
    companies: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        companies.append(await _fresh_company(env))
        company = str(companies[-1])
        if action == "read":
            return Call("GET", "/api/v1/accounting/periods", params={"company_id": company})
        body: dict[str, object] = {"company_id": company, "until": str(LOCKED), "expected": None}
        if action == "reopen":
            async with env.factory() as session:
                scope = DataScope(all=True)
                with tenant_context(env.tenant_id, user_id=env.world.owner_id, scope=scope):
                    await PeriodService(session).close(companies[-1], LOCKED, expected=None)
                    await session.commit()
            body |= {"until": None, "expected": str(LOCKED), "reason": "Koreksi"}
        return Call("POST", f"/api/v1/accounting/periods/{action}", json=body)

    async def intact(env: SeedEnv) -> bool:
        version = await _version(env, "accounting_period_locks", "company_id", companies[-1])
        return version == (1 if action == "reopen" else None)

    return IsolationSpec(seed=seed, intact=None if action == "read" else intact)


async def _export_sources_seed(env: SeedEnv) -> Call:
    """Hanya tenant A yang diarsipkan dan memakai modul `products` (harness menyalakannya di semua
    tenant, jadi di tenant lain dimatikan): respons B tak boleh memuat keduanya."""
    async with env.admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenant_plans (tenant_id, plan_code, status, overrides) "
                "VALUES (:t, 'business', 'archived', '{}') "
                "ON CONFLICT (tenant_id) DO UPDATE SET plan_code = excluded.plan_code, "
                "status = excluded.status"
            ),
            {"t": env.tenant_id},
        )
        await conn.execute(
            text(
                "UPDATE tenant_modules SET enabled = false "
                "WHERE module_key = 'products' AND tenant_id <> :t"
            ),
            {"t": env.tenant_id},
        )
    return Call("GET", "/api/v1/meta/exports", ids=('"archived":true', '"products.unit"'))


async def _preview_seed(env: SeedEnv) -> Call:
    body = {"company_id": str(env.world.company_x), "pattern": "{COMPANY}/{SEQ:4}"}
    return Call("POST", f"{_NUM}/preview", json=body)


async def _no_counters(env: SeedEnv) -> bool:
    sql = "SELECT count(*) FROM number_series_counters WHERE tenant_id = :t"
    async with env.admin.connect() as conn:
        return await conn.scalar(text(sql), {"t": env.tenant_id}) == 0


SPECS.update(
    {
        # Rute `member` yang sengaja TIDAK di-EXEMPT: respons memuat definisi custom field tenant.
        # Tanpa permission `view` entitas → 404 identik (bukan 403). Metadata statis sama untuk
        # semua tenant; isolasi definisi custom field diuji di tests/integration/test_meta_api.py.
        ("GET", "/api/v1/meta/models/{model_key}"): IsolationSpec(
            seed=_meta_seed,
            cross_tenant="empty",
            extra_permissions=("org.company.view",),
            no_permission_status=404,
        ),
        # Rute `member` terbuka bagi semua anggota (200 tanpa permission, daftar kosong): ekspor
        # tetap boleh saat arsip (ADR 0020 §6, ADR 0015 B1) dan isinya hanya kunci model dari
        # registry kode yang disaring permission pemanggil. Status arsip dan modul aktif milik
        # tenant; isi per permission diuji di tests/integration/test_plan_read_only.py.
        ("GET", "/api/v1/meta/exports"): IsolationSpec(
            seed=_export_sources_seed,
            cross_tenant="empty",
            extra_permissions=("products.unit.view", "products.unit.export"),
            no_permission_status=200,
        ),
        ("GET", f"{_NUM}/series"): IsolationSpec(seed=_series_list_seed, cross_tenant="empty"),
        # Daftar tetap dari registry kode, tanpa baca data tenant.
        ("GET", f"{_NUM}/doc-types"): IsolationSpec(seed=_doc_types_seed, cross_tenant="self"),
        ("GET", f"{_NUM}/series/{{series_id}}"): IsolationSpec(seed=_series_get_seed),
        ("PATCH", f"{_NUM}/series/{{series_id}}"): _series_patch_spec(),
        ("POST", f"{_NUM}/series"): _series_post_spec(),
        ("POST", "/api/v1/accounting/account-templates"): _account_template_spec(),
        ("GET", "/api/v1/accounting/periods"): _periods_spec("read"),
        ("POST", "/api/v1/accounting/periods/close"): _periods_spec("close"),
        ("POST", "/api/v1/accounting/periods/reopen"): _periods_spec("reopen"),
        ("POST", f"{_NUM}/preview"): IsolationSpec(seed=_preview_seed, intact=_no_counters),
    }
)
SPECS.update(journal_specs())


# ------------------------------------------------------------------ IAM: status member (#65)
_IAM = "/api/v1/iam"


def _member_status_spec(action: str, *, start: str, expected_after_attack: str) -> IsolationSpec:
    """Member BARU di tenant A berstatus `start`; serangan B → 404 dan status tak berubah."""
    holder: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        _, _, member_id, _ = await add_member(env.admin, env.tenant_id, status=start)
        if env.user_id is None:
            holder.append(member_id)
        return Call("POST", f"{_IAM}/members/{member_id}/{action}")

    async def intact(env: SeedEnv) -> bool:
        async with env.admin.connect() as conn:
            row = await conn.execute(
                text("SELECT status FROM iam_memberships WHERE id = :i"), {"i": holder[-1]}
            )
            return row.scalar_one() == expected_after_attack

    return IsolationSpec(seed=seed, intact=intact)


SPECS.update(
    {
        ("POST", f"{_IAM}/members/{{membership_id}}/suspend"): _member_status_spec(
            "suspend", start="active", expected_after_attack="active"
        ),
        ("POST", f"{_IAM}/members/{{membership_id}}/reactivate"): _member_status_spec(
            "reactivate", start="inactive", expected_after_attack="inactive"
        ),
    }
)


async def _fresh_role(env: SeedEnv) -> UUID:
    async with tenant_session(env.admin, env.tenant_id) as session:
        role = await iam_services.create_role(session, actor_id=None, name=f"R-{uuid7().hex[-12:]}")
        role_id = role.id
        await session.commit()
        return role_id


async def _permissions_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_IAM}/permissions")  # katalog statis, sama untuk semua tenant


async def _role_list_seed(env: SeedEnv) -> Call:
    return Call(
        "GET",
        f"{_IAM}/roles",
        params={"page_size": 200},
        ids=(str(await _fresh_role(env)),),
    )


async def _role_get_seed(env: SeedEnv) -> Call:
    return Call("GET", f"{_IAM}/roles/{await _fresh_role(env)}")


def _role_post_spec() -> IsolationSpec:
    names: list[str] = []

    async def seed(env: SeedEnv) -> Call:
        names.append(f"R-{uuid7().hex[-12:]}")
        return Call("POST", f"{_IAM}/roles", json={"name": names[-1]})

    async def intact(env: SeedEnv) -> bool:  # tenant B membuat role di tenant B, bukan A
        sql = "SELECT count(*) FROM iam_roles WHERE tenant_id = :t AND name = :n"
        async with env.admin.connect() as conn:
            row = await conn.execute(text(sql), {"t": env.tenant_id, "n": names[-1]})
            return bool(row.scalar_one() == 0)

    return IsolationSpec(seed=seed, intact=intact, cross_tenant="own_tenant", own_table="iam_roles")


def _role_patch_spec() -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append(await _fresh_role(env))
        body = {"name": f"X-{uuid7().hex[-12:]}"}
        return Call("PATCH", f"{_IAM}/roles/{ids[-1]}", json=body, headers=_V1)

    async def intact(env: SeedEnv) -> bool:
        async with env.admin.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT version, name FROM iam_roles WHERE id = :i"), {"i": ids[-1]}
                )
            ).one()
        return bool(row.version == 1 and row.name.startswith("R-"))

    return IsolationSpec(seed=seed, intact=intact)


def _role_delete_spec() -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append(await _fresh_role(env))
        return Call("DELETE", f"{_IAM}/roles/{ids[-1]}", headers=_V1)

    async def intact(env: SeedEnv) -> bool:
        sql = "SELECT version = 1 AND deleted_at IS NULL FROM iam_roles WHERE id = :i"
        async with env.admin.connect() as conn:
            return bool((await conn.execute(text(sql), {"i": ids[-1]})).scalar_one())

    return IsolationSpec(seed=seed, intact=intact)


SPECS.update(
    {
        ("GET", f"{_IAM}/permissions"): IsolationSpec(seed=_permissions_seed, cross_tenant="self"),
        ("GET", f"{_IAM}/roles"): IsolationSpec(seed=_role_list_seed, cross_tenant="empty"),
        ("GET", f"{_IAM}/roles/{{role_id}}"): IsolationSpec(seed=_role_get_seed),
        ("POST", f"{_IAM}/roles"): _role_post_spec(),
        ("PATCH", f"{_IAM}/roles/{{role_id}}"): _role_patch_spec(),
        ("DELETE", f"{_IAM}/roles/{{role_id}}"): _role_delete_spec(),
    }
)


async def _member_list_seed(env: SeedEnv) -> Call:
    _, _, member_id, _ = await add_member(env.admin, env.tenant_id)
    return Call("GET", f"{_IAM}/members", params={"page_size": 200}, ids=(str(member_id),))


async def _member_get_seed(env: SeedEnv) -> Call:
    _, _, member_id, _ = await add_member(env.admin, env.tenant_id)
    return Call("GET", f"{_IAM}/members/{member_id}")


async def _member_photo_seed(env: SeedEnv) -> Call:
    user_id, _, member_id, _ = await add_member(env.admin, env.tenant_id)
    await add_photo(env.admin, user_id, b"foto")
    return Call("GET", f"{_IAM}/members/{member_id}/photo")


def _member_access_spec(part: str) -> IsolationSpec:
    """Ganti role/scope member BARU tenant A; `intact` = role, scope, dan versinya tetap."""
    ids: list[tuple[UUID, int]] = []

    async def seed(env: SeedEnv) -> Call:
        scopes = [ScopeSpec(env.world.company_x)]
        _, _, member_id, _ = await add_member(
            env.admin, env.tenant_id, permissions=[], scopes=scopes
        )
        async with env.admin.connect() as conn:
            sql = text("SELECT version FROM iam_memberships WHERE id = :i")
            version = (await conn.execute(sql, {"i": member_id})).scalar_one()
        if env.user_id is None:
            ids.append((member_id, version))
        body = {"role_ids": []} if part == "roles" else {"scope_all": False, "scopes": []}
        url = f"{_IAM}/members/{member_id}/{part}"
        return Call("PUT", url, json=body, headers={"If-Match": str(version)})

    async def intact(env: SeedEnv) -> bool:
        sql = """
            SELECT m.version,
                   (SELECT count(*) FROM iam_membership_roles r
                    WHERE r.membership_id = m.id AND r.deleted_at IS NULL) AS roles,
                   (SELECT count(*) FROM iam_membership_scopes s
                    WHERE s.membership_id = m.id AND s.deleted_at IS NULL) AS scopes
            FROM iam_memberships m WHERE m.id = :i
        """
        member_id, version = ids[-1]
        async with env.admin.connect() as conn:
            row = (await conn.execute(text(sql), {"i": member_id})).one()
        return tuple(row) == (version, 1, 1)

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=("iam.member.view",))


SPECS.update(
    {
        ("GET", f"{_IAM}/members"): IsolationSpec(seed=_member_list_seed, cross_tenant="empty"),
        ("GET", f"{_IAM}/members/{{membership_id}}"): IsolationSpec(seed=_member_get_seed),
        ("GET", f"{_IAM}/members/{{membership_id}}/photo"): IsolationSpec(seed=_member_photo_seed),
        ("PUT", f"{_IAM}/members/{{membership_id}}/roles"): _member_access_spec("roles"),
        ("PUT", f"{_IAM}/members/{{membership_id}}/scopes"): _member_access_spec("scopes"),
    }
)


# ------------------------------------------------------------------ IAM: undangan (#65)
_INV = f"{_IAM}/invitations"
_INVITE = ("iam.member.view", "iam.member.create")


async def _invitation(env: SeedEnv) -> UUID:
    async with tenant_session(env.admin, env.tenant_id) as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id):
            row = await iam_invitations.invite(
                session,
                auth=AuthService(session, get_access_token_codec(), get_settings()),
                actor_id=env.world.owner_id,
                email=f"iso-{uuid7().hex}@example.com",
                role_ids=[],
                scope_all=True,
                scopes=[],
                email_lang=None,
            )
            invitation_id = row.id
            await session.commit()
            return invitation_id


async def _invitation_list_seed(env: SeedEnv) -> Call:
    return Call("GET", _INV, params={"page_size": 200}, ids=(str(await _invitation(env)),))


def _invitation_spec(method: str, suffix: str) -> IsolationSpec:
    """Undangan BARU tenant A; `intact` = versi, token, dan statusnya tidak berubah."""
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        invitation_id = await _invitation(env)
        if env.user_id is None:
            ids.append(invitation_id)
        return Call(method, f"{_INV}/{invitation_id}{suffix}")

    async def intact(env: SeedEnv) -> bool:
        sql = (
            "SELECT version = 1 AND deleted_at IS NULL AND email_token_hash IS NULL "
            "AND link_token_hash IS NULL FROM iam_invitations WHERE id = :i"
        )
        async with env.admin.connect() as conn:
            return bool((await conn.execute(text(sql), {"i": ids[-1]})).scalar_one())

    return IsolationSpec(seed=seed, intact=intact, extra_permissions=_INVITE)


def _invitation_create_spec() -> IsolationSpec:
    """Role milik tenant A tidak bisa diberikan lewat undangan di tenant B (sama dengan tak ada)."""

    async def seed(env: SeedEnv) -> Call:
        _, _, _, role_id = await add_member(env.admin, env.tenant_id, permissions=[])
        body = {
            "email": f"iso-{uuid7().hex}@example.com",
            "role_ids": [str(role_id)],
            "scope_all": False,
            "scopes": [],
            "send_email": False,
        }
        return Call("POST", _INV, json=body)

    async def intact(env: SeedEnv) -> bool:
        async with env.admin.connect() as conn:
            sql = "SELECT count(*) = 0 FROM iam_invitations WHERE tenant_id = :t"
            return bool((await conn.execute(text(sql), {"t": env.tenant_id})).scalar_one())

    return IsolationSpec(
        seed=seed, intact=intact, cross_tenant="reference_invalid", extra_permissions=_INVITE
    )


SPECS.update(
    {
        ("GET", _INV): IsolationSpec(seed=_invitation_list_seed, cross_tenant="empty"),
        ("POST", _INV): _invitation_create_spec(),
        ("POST", f"{_INV}/{{invitation_id}}/resend"): _invitation_spec("POST", "/resend"),
        ("POST", f"{_INV}/{{invitation_id}}/link"): _invitation_spec("POST", "/link"),
        ("DELETE", f"{_INV}/{{invitation_id}}"): _invitation_spec("DELETE", ""),
    }
)

# ------------------------------------------------------------------ saved view (#367)
# Rute `member`; izin `view` model diperiksa service (404). Seed serangan = view milik user lain di
# tenant A; seed kontrol = milik pemanggil kontrol.
_VIEWS = "/api/v1/views"
_VIEW_MODEL = ("org.company.view",)


class _SeededView:
    """View yang dibuat seed serangan terakhir (dibaca `intact`)."""

    def __init__(self) -> None:
        self.row: tuple[UUID, str, bool, int] | None = None


async def _seed_view(env: SeedEnv, holder: _SeededView, *, is_default: bool = False) -> UUID:
    user_id = env.user_id or (await new_user(env.admin))[0]
    name = f"iso-{uuid7().hex}"
    async with tenant_session(env.admin, env.tenant_id) as session:
        row = SavedView(
            user_id=user_id,
            model_key="org.company",
            name=name,
            definition={},
            is_default=is_default,
        )
        session.add(row)
        await session.flush()
        view_id = row.id
        await session.commit()
    if env.user_id is None:
        holder.row = (view_id, name, is_default, 1)
    return view_id


def _view_spec(
    method: str, suffix: str = "", *, is_default: bool = False, **call: Any
) -> IsolationSpec:
    holder = _SeededView()

    async def seed(env: SeedEnv) -> Call:
        view_id = await _seed_view(env, holder, is_default=is_default)
        return Call(method, f"{_VIEWS}/{view_id}{suffix}", **call)

    async def intact(env: SeedEnv) -> bool:
        assert holder.row is not None
        async with env.admin.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT id, name, is_default, version FROM saved_views WHERE id = :i"),
                    {"i": holder.row[0]},
                )
            ).one_or_none()
        return row is not None and tuple(row) == holder.row

    return IsolationSpec(
        seed=seed, intact=intact, extra_permissions=_VIEW_MODEL, no_permission_status=404
    )


async def _views_list_seed(env: SeedEnv) -> Call:
    view_id = await _seed_view(env, _SeededView())
    return Call("GET", _VIEWS, params={"model": "org.company"}, ids=(str(view_id),))


def _views_post_spec() -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        body = {"model": "org.company", "name": f"iso-{uuid7().hex}", "definition": {}}
        return Call("POST", _VIEWS, json=body)

    async def intact(env: SeedEnv) -> bool:
        async with env.admin.connect() as conn:
            sql = "SELECT count(*) FROM saved_views WHERE tenant_id = :t"
            return await conn.scalar(text(sql), {"t": env.tenant_id}) == 0

    return IsolationSpec(
        seed=seed,
        intact=intact,
        cross_tenant="own_tenant",
        own_table="saved_views",
        extra_permissions=_VIEW_MODEL,
        no_permission_status=404,
    )


SPECS.update(
    {
        ("GET", _VIEWS): IsolationSpec(
            seed=_views_list_seed,
            cross_tenant="empty",
            extra_permissions=_VIEW_MODEL,
            no_permission_status=404,
        ),
        ("POST", _VIEWS): _views_post_spec(),
        ("PUT", f"{_VIEWS}/{{view_id}}"): _view_spec(
            "PUT", json={"name": "diubah"}, headers={"If-Match": "1"}
        ),
        ("DELETE", f"{_VIEWS}/{{view_id}}"): _view_spec("DELETE"),
        ("PUT", f"{_VIEWS}/{{view_id}}/default"): _view_spec("PUT", "/default"),
        ("DELETE", f"{_VIEWS}/{{view_id}}/default"): _view_spec(
            "DELETE", "/default", is_default=True
        ),
    }
)


SPECS.update(generated_specs())
