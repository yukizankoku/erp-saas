"""Registry isolasi rute produksi (`app.main`): spesifikasi + pengecualian berjustifikasi.

Menambah endpoint = wajib menambah entri di sini (atau test di `tests/test_isolation_meta.py`
gagal). Pengecualian hanya untuk rute publik/terautentikasi-tanpa-tenant/internal; rute
`require_permission` tidak bisa dikecualikan — wajib `IsolationSpec` dengan `seed`.
"""

from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.modules.org.schemas import BranchCreate, CompanyCreate, WarehouseCreate
from app.modules.org.services import BranchService, CompanyService, WarehouseService
from tests.isolation.harness import Call, IsolationSpec, Mode, RouteKey, SeedEnv

A = "/api/v1/auth"
_AUTH_USER_SCOPED = (
    "terautentikasi tanpa tenant; data dibatasi `principal.user_id` (bukan data tenant); "
    "isolasi antar-user: test_auth.test_cannot_see_or_revoke_sessions_of_other_users"
)
_PUBLIC = "publik tanpa autentikasi dan tanpa data tenant"

EXEMPT: dict[RouteKey, str] = {
    ("POST", f"{A}/login"): f"{_PUBLIC} (login; menghasilkan token)",
    ("POST", f"{A}/refresh"): f"{_PUBLIC}; dibatasi kepemilikan refresh token",
    ("POST", f"{A}/password-reset/request"): f"{_PUBLIC}; respons identik (anti-enumerasi)",
    ("POST", f"{A}/password-reset/confirm"): f"{_PUBLIC}; dibatasi token reset sekali pakai",
    ("POST", f"{A}/mfa/verify"): f"{_PUBLIC}; dibatasi tantangan MFA hasil login (ADR 0007)",
    ("POST", f"{A}/logout"): _AUTH_USER_SCOPED,
    ("GET", f"{A}/me"): _AUTH_USER_SCOPED,
    ("GET", f"{A}/sessions"): _AUTH_USER_SCOPED,
    ("DELETE", f"{A}/sessions/{{session_id}}"): _AUTH_USER_SCOPED,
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
    ("GET", "/api/v1/health"): f"{_PUBLIC}; tanpa akses data",
    ("GET", "/api/v1/health/db"): f"{_PUBLIC}; hanya `SELECT current_database()`",
}


def _fail_closed(method: str, url: str, json: object = None) -> IsolationSpec:
    async def seed(_: SeedEnv) -> Call:
        # Placeholder fail-closed menolak sebelum payload/ID diperiksa; UUID nol cukup.
        return Call(method, url, json=json)

    return IsolationSpec(seed=seed, mode=Mode.DENY_ALL)


_ATT = "/api/v1/attachments"
_ZERO = "00000000-0000-0000-0000-000000000000"
SPECS: dict[RouteKey, IsolationSpec] = {
    # Lampiran (#69): `get_tenant_scope` menolak semua sampai RBAC terintegrasi (tindak lanjut
    # #64). Ganti dengan IsolationSpec(mode TENANT) saat `require_permission` dipasang.
    ("POST", f"{_ATT}/uploads"): _fail_closed(
        "POST",
        f"{_ATT}/uploads",
        {"parent_model": "x", "parent_id": _ZERO, "filename": "a.txt", "size_bytes": 1},
    ),
    ("POST", f"{_ATT}/{{attachment_id}}/confirm"): _fail_closed("POST", f"{_ATT}/{_ZERO}/confirm"),
    ("GET", _ATT): _fail_closed("GET", f"{_ATT}?parent_model=x&parent_id={_ZERO}"),
    ("GET", f"{_ATT}/{{attachment_id}}/download-url"): _fail_closed(
        "GET", f"{_ATT}/{_ZERO}/download-url"
    ),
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


def _get_spec(path: str, fresh: Callable[[SeedEnv], Awaitable[UUID]]) -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        return Call("GET", f"{_ORG}/{path}/{await fresh(env)}")

    return IsolationSpec(seed=seed)


def _list_spec(path: str, fresh: Callable[[SeedEnv], Awaitable[UUID]]) -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        return Call("GET", f"{_ORG}/{path}", ids=(str(await fresh(env)),))

    return IsolationSpec(seed=seed, cross_tenant="empty")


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
        ("GET", f"{_ORG}/companies"): _list_spec("companies", _fresh_company),
        ("GET", f"{_ORG}/companies/{{company_id}}"): _get_spec("companies", _fresh_company),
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
