"""Harness isolasi tenant & permission untuk SEMUA rute (PRD §6.4 lapis 3, §10.7).

Dua bagian:
1. **Inventaris & cakupan** (murni, tanpa DB): setiap `APIRoute` aplikasi wajib punya tepat satu
   dari (a) pengecualian eksplisit berjustifikasi (`EXEMPT`), atau (b) `IsolationSpec`
   (`SPECS`). Rute baru tanpa keduanya, spesifikasi/pengecualian yatim, dan pengecualian untuk
   rute berpenanda `permission` → `isolation_gaps` tidak kosong → CI merah.
   Dibangun di atas penanda akses `tests/test_route_access_meta.py` (tidak diduplikasi).
2. **Runner** (butuh PostgreSQL + RLS, fixture `tests/integration`): untuk rute berspesifikasi
   - tanpa token → 401;
   - member tenant A tanpa permission rute → 403;
   - member tenant A dengan permission → sukses (kontrol: seed valid & endpoint bisa dipakai);
   - member tenant B (permission sama) memanggil data tenant A → 404 / kosong (sesuai spec);
   - member tenant B dengan token berisi tenant A → 403.

Cara memperoleh principal/tenant TERPUSAT di `principal_headers` — sesuaikan di sini bila
tenant pindah ke access token (PR #74) atau mekanisme login berubah.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.iam.markers import AUTHENTICATED, INTERNAL_SECRET, MEMBER, PERMISSION, PUBLIC
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.test_route_access_meta import _fail_closed, api_routes, route_markers

RouteKey = tuple[str, str]  # (METHOD, path ber-prefix, mis. ("GET", "/api/v1/org/companies/{id}"))

# Jenis penanda yang boleh dikecualikan dari isolasi tenant; `permission` TIDAK boleh.
EXEMPTABLE_KINDS = frozenset({PUBLIC, AUTHENTICATED, INTERNAL_SECRET, MEMBER})


class Mode(StrEnum):
    TENANT = "tenant"  # rute `require_permission`: uji penuh isolasi tenant + permission
    DENY_ALL = "deny_all"  # placeholder fail-closed (belum ada RBAC): wajib menolak SEMUA caller


@dataclass(frozen=True, slots=True)
class Call:
    """Satu pemanggilan endpoint (URL sudah terisi id data tenant A)."""

    method: str
    url: str
    json: Any = None
    content: bytes | None = None  # body mentah (mis. berkas impor)
    params: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)  # mis. X-Company-Id
    # Id data tenant A pada respons (mode "empty": kontrol A wajib memuatnya, B tidak boleh).
    ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SeedEnv:
    admin: AsyncEngine
    factory: async_sessionmaker[AsyncSession]
    world: World  # tenant A yang sudah ter-provision (company/cabang/gudang)
    # Hanya saat seed kontrol: user (member tenant A) yang akan memanggil. Rute data-milik-user
    # (mis. notifikasi) memakainya agar data seed milik si pemanggil kontrol; None = seed serangan.
    user_id: UUID | None = None

    @property
    def tenant_id(self) -> UUID:
        return self.world.tenant_id


@dataclass(frozen=True, slots=True)
class IsolationSpec:
    """Cara menguji satu rute: `seed` membuat data di tenant A dan mengembalikan `Call`-nya.

    `seed` WAJIB membuat data BARU setiap dipanggil (runner memanggilnya terpisah untuk serangan
    tenant B dan kontrol member A, agar rute mutasi/hapus tidak membuat hasil B hijau palsu).
    Rute selain GET wajib menyertakan `intact` (data A tetap utuh setelah serangan B).
    """

    seed: Callable[[SeedEnv], Awaitable[Call]] | None = None
    mode: Mode = Mode.TENANT
    # Perilaku tenant B pada data A: "not_found" = 404; "empty" = 200 tanpa data A (id/total);
    # "file" = seperti "empty" untuk respons berkas teks (CSV): `Call.ids` berisi teks unik data A;
    # "denied" = 403/404 (mis. header company milik A ditolak sebelum lookup).
    # "reference_invalid" = 422 (POST yang merujuk id milik A; sama dengan id tak ada, tanpa
    # oracle); "own_tenant" = 2xx tetapi tertulis di tenant B (POST tanpa referensi) — pasangkan
    # dengan `intact` yang memastikan A tidak berubah.
    # "self" = 2xx karena rute hanya bekerja atas data milik pemanggil sendiri (tanpa id data A);
    # isolasi dibuktikan oleh `intact` (data A tak berubah), jadi `intact` wajib untuk rute non-GET.
    cross_tenant: Literal[
        "not_found", "empty", "file", "denied", "reference_invalid", "own_tenant", "self"
    ] = "not_found"
    extra_permissions: tuple[str, ...] = ()  # permission lain yang dibutuhkan handler
    # Status member tenant A tanpa permission. Rute `require_permission`: 403. Rute `member` yang
    # memeriksa permission entitas di service (mis. meta, ADR 0019): 404 identik (tanpa oracle);
    # `extra_permissions` wajib berisi permission entitas itu.
    # 200 hanya untuk rute `member` yang memang terbuka bagi semua anggota atas keputusan PO, dengan
    # test isi dan cakupan tersendiri (mis. `/org/companies/choices`, ADR 0008 §13). Rute atas data
    # pemanggil sendiri (notifikasi, ADR 0017 §3) tidak butuh `extra_permissions`: 200, atau 404
    # bila rutenya menunjuk data milik anggota lain di tenant yang sama. Isi responsnya diperiksa:
    # anggota lain di tenant A tidak boleh melihat `Call.ids`.
    no_permission_status: int = 403
    # Opsional: setelah serangan lintas-tenant, data A harus tetap utuh (rute mutasi).
    intact: Callable[[SeedEnv], Awaitable[bool]] | None = None
    # Opsional: setelah kontrol A, datanya memang berubah (mis. impor gagal tetap menjawab 200).
    effect: Callable[[SeedEnv], Awaitable[bool]] | None = None
    # Dokumen berbaris (ADR 0024): panggilan tenant kedua atas datanya sendiri, dengan baris yang
    # merujuk data tenant pertama (`foreign(a, b)`); `foreign(a, a)` = kontrolnya.
    foreign: Callable[[SeedEnv, SeedEnv], Awaitable[Call]] | None = None
    # Mode "own_tenant": tabel tempat baris hasil POST (id di respons) wajib mendarat di tenant B.
    own_table: str | None = None
    # Kebocoran yang sudah diketahui: test dijalankan `xfail(strict=True)` dengan alasan ini.
    xfail: str | None = None


# ----------------------------------------------------------------------------- cakupan
def route_kind(markers: list[tuple[str, str | None]]) -> str | None:
    return markers[0][0] if len(markers) == 1 else None


def inventory(app: FastAPI) -> dict[RouteKey, tuple[str | None, str | None, bool]]:
    """(METHOD, path) → (jenis penanda, kode permission, fail-closed?) untuk semua rute."""
    result: dict[RouteKey, tuple[str | None, str | None, bool]] = {}
    for route in api_routes(app):
        markers = route_markers(route)
        kind = route_kind(markers)
        code = markers[0][1] if kind == PERMISSION else None
        for method in sorted((route.methods or set()) - {"HEAD", "OPTIONS"}):
            result[(method, route.path or "")] = (kind, code, _fail_closed(route))
    return result


def isolation_gaps(
    app: FastAPI,
    specs: dict[RouteKey, IsolationSpec],
    exemptions: dict[RouteKey, str],
) -> list[str]:
    """Pelanggaran cakupan; kosong = setiap rute punya spesifikasi atau pengecualian sah."""
    routes = inventory(app)
    problems: list[str] = []
    for key in sorted(routes):
        kind, _, closed = routes[key]
        label = f"{key[0]} {key[1]}"
        exempt, spec = key in exemptions, key in specs
        if exempt and spec:
            problems.append(f"{label}: ada di EXEMPT sekaligus SPECS")
        elif exempt:
            if kind not in EXEMPTABLE_KINDS:
                problems.append(f"{label}: rute {kind or 'tanpa penanda'} tidak boleh dikecualikan")
            if not exemptions[key].strip():
                problems.append(f"{label}: pengecualian tanpa justifikasi")
        elif spec:
            problems.extend(_spec_problems(label, kind, closed, key[0], specs[key]))
        else:
            problems.append(f"{label}: tanpa spesifikasi isolasi (tambah ke SPECS atau EXEMPT)")
    for key in sorted((set(specs) | set(exemptions)) - set(routes)):
        problems.append(f"{key[0]} {key[1]}: spesifikasi/pengecualian yatim (rute tidak ada)")
    return problems


def _spec_problems(
    label: str, kind: str | None, closed: bool, method: str, spec: IsolationSpec
) -> list[str]:
    if spec.mode is Mode.TENANT:
        member_ok = kind == MEMBER and (
            bool(spec.extra_permissions) or spec.no_permission_status in (200, 404)
        )
        found = (
            []
            if kind == PERMISSION or member_ok
            else [f"{label}: mode tenant wajib rute `permission`"]
        )
        if spec.seed is None:
            found.append(f"{label}: spesifikasi tenant tanpa seed")
        if method != "GET" and spec.intact is None:
            found.append(f"{label}: rute {method} wajib `intact` (data A utuh setelah serangan B)")
        return found
    if kind is not None or not closed:  # DENY_ALL hanya untuk rute placeholder fail-closed
        return [f"{label}: mode deny_all hanya untuk rute placeholder fail-closed"]
    return []


def coverage(
    app: FastAPI, specs: dict[RouteKey, IsolationSpec], exemptions: dict[RouteKey, str]
) -> tuple[int, int, int]:
    """(total rute, rute berspesifikasi, rute dikecualikan) untuk laporan."""
    routes = inventory(app)
    return len(routes), len(set(routes) & set(specs)), len(set(routes) & set(exemptions))


# ----------------------------------------------------------------------------- runner
@dataclass(slots=True)
class IsoEnv:
    app: Any
    client: httpx.AsyncClient
    admin: AsyncEngine
    factory: async_sessionmaker[AsyncSession]


async def principal_headers(
    env: IsoEnv, tenant_id: UUID, permissions: list[str] | None, *, token_tenant: UUID | None = None
) -> dict[str, str]:
    """SATU-SATUNYA tempat test memperoleh principal+tenant: member baru di `tenant_id` dengan
    role berisi `permissions` (None → tanpa role), token ber-tenant `token_tenant or tenant_id`.
    Ubah di sini saat tenant diambil dari access token hasil login (PR #74)."""
    _, headers = await principal_with_user(env, tenant_id, permissions, token_tenant=token_tenant)
    return headers


async def principal_with_user(
    env: IsoEnv, tenant_id: UUID, permissions: list[str] | None, *, token_tenant: UUID | None = None
) -> tuple[UUID, dict[str, str]]:
    """Sama dengan `principal_headers`, ditambah `user_id` member yang dibuat."""
    user_id, email, *_ = await add_member(
        env.admin, tenant_id, permissions=permissions, scope_all=True
    )
    headers = await tenant_headers(env.app, env.client, user_id, email, token_tenant or tenant_id)
    return user_id, headers


async def _send(env: IsoEnv, call: Call, headers: dict[str, str]) -> httpx.Response:
    return await env.client.request(
        call.method,
        call.url,
        json=call.json,
        content=call.content,
        params=call.params,
        headers={**call.headers, **headers},
    )


def _body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return _NOT_JSON


_NOT_JSON = object()


def _check_empty(
    cross: httpx.Response, control: httpx.Response, ids: tuple[str, ...], attacked: tuple[str, ...]
) -> str | None:
    """Pesan kegagalan mode "empty" (None = lolos): kontrol A berisi id A; B tanpa id A/total."""
    if not ids:
        return "spesifikasi mode empty wajib `Call.ids` (id data tenant A)"
    if _body(control) is _NOT_JSON or any(i not in control.text for i in ids):
        return f"kontrol A tidak memuat id seed: {control.text[:120]}"
    body = _body(cross)
    if cross.status_code != 200 or body is _NOT_JSON:
        return f"{cross.status_code} {cross.text[:120]} (wajib 200 JSON)"
    if any(i in cross.text for i in (*ids, *attacked)):
        return "respons B memuat id data tenant A"
    # Tenant B punya datanya sendiri: yang dilarang hanya data A (id, atau total/count yang
    # menghitung baris A, yakni tidak sama dengan jumlah item yang dikembalikan).
    if isinstance(body, dict) and isinstance(body.get("items"), list):
        for key in ("total", "count"):
            if key in body and body[key] != len(body["items"]):
                return f"{key} B = {body[key]} tidak cocok dengan {len(body['items'])} item"
    return None


def _check_file(cross: httpx.Response, control: httpx.Response, call: Call, own: Call) -> list[str]:
    """Mode "file": berkas kontrol A memuat teks unik seed; berkas B tidak memuat data A."""
    if not own.ids or any(i not in control.text for i in own.ids):
        return [f"kontrol A tidak memuat teks seed: {control.text[:120]}"]
    if cross.status_code != 200:
        return [f"{cross.status_code} {cross.text[:120]} (wajib 200)"]
    if any(i in cross.text for i in (*call.ids, *own.ids)):
        return ["berkas B memuat data tenant A"]
    return []


async def _check_own_tenant(
    env: IsoEnv, spec: IsolationSpec, cross: httpx.Response, world_b: World
) -> list[str]:
    if spec.own_table is None:
        return ["spesifikasi own_tenant wajib `own_table`"]
    body = _body(cross)
    row_id = body.get("id") if isinstance(body, dict) else None
    if row_id is None:
        return ["respons own_tenant tanpa `id`"]
    async with env.admin.connect() as conn:
        owner = await conn.scalar(
            text(f"SELECT tenant_id FROM {spec.own_table} WHERE id = :i"),  # noqa: S608
            {"i": UUID(str(row_id))},
        )
    if owner != world_b.tenant_id:
        return [f"baris hasil POST tidak mendarat di tenant B (tenant_id={owner})"]
    return []


async def _check_foreign(
    env: IsoEnv,
    foreign: Callable[[SeedEnv, SeedEnv], Awaitable[Call]],
    seed_a: SeedEnv,
    world_b: World,
    member_b: dict[str, str],
) -> list[str]:
    call = await foreign(seed_a, replace(seed_a, world=world_b))
    response = await _send(env, call, member_b)
    body = _body(response)
    errors = body.get("errors", []) if isinstance(body, dict) else []
    # Harus ditolak pemeriksaan rujukan baris, bukan kebetulan oleh FK database atau sebab lain.
    refused = any(
        e.get("code") == "record.reference_invalid" and e["loc"][:2] == ["body", "lines"]
        for e in errors
    )
    if response.status_code != 422 or not refused:
        return [f"baris merujuk data tenant A: {response.status_code} {response.text[:200]}"]
    return []


async def run_isolation(
    env: IsoEnv,
    spec: IsolationSpec,
    permission: str | None,
    world_a: World,
    world_b: World,
) -> list[str]:
    """Jalankan semua pemeriksaan satu rute; kembalikan daftar kegagalan (kosong = lolos)."""
    assert spec.seed is not None
    seed_env = SeedEnv(env.admin, env.factory, world_a)
    call = await spec.seed(seed_env)
    failures: list[str] = []

    if spec.mode is Mode.DENY_ALL:
        owner = await principal_headers(env, world_a.tenant_id, None)
        for who, headers in (("tanpa token", {}), ("member tenant A", owner)):
            status = (await _send(env, call, headers)).status_code
            if status != 403:
                failures.append(f"fail-closed: {who} → {status} (wajib 403)")
        return failures

    # Rute `member`: izin dari spec, atau memang tanpa izin (kontrol A wajib tetap sukses).
    assert permission is not None or spec.extra_permissions or spec.no_permission_status != 403
    needed = sorted({*([permission] if permission else []), *spec.extra_permissions})

    # Serangan (tanpa token, tanpa permission, tenant B, token palsu) berjalan SEBELUM kontrol A
    # pada data segar; kontrol A memakai seed baru agar mutasi kontrol tak memengaruhi serangan.
    status = (await _send(env, call, {})).status_code
    if status != 401:
        failures.append(f"tanpa token → {status} (wajib 401)")

    nobody = await principal_headers(env, world_a.tenant_id, [])
    other = await _send(env, call, nobody)
    status = other.status_code
    if status != spec.no_permission_status:
        failures.append(f"member A tanpa permission → {status} (wajib {spec.no_permission_status})")
    if not needed:  # rute data-sendiri: tidak ada izin yang membatasi anggota lain di tenant A
        if call.method == "GET" and not call.ids:
            failures.append(
                "rute data-sendiri wajib `Call.ids` agar isolasi antar-anggota terbukti"
            )
        if any(i in other.text for i in call.ids):
            failures.append("anggota lain di tenant A melihat data yang bukan miliknya")

    member_b = await principal_headers(env, world_b.tenant_id, needed)
    cross = await _send(env, call, member_b)

    forged = await principal_headers(env, world_b.tenant_id, needed, token_tenant=world_a.tenant_id)
    forged_resp = await _send(env, call, forged)
    if forged_resp.status_code not in (401, 403):
        failures.append(
            f"member B dengan token tenant A → {forged_resp.status_code} (wajib 401/403)"
        )

    if spec.intact is not None and not await spec.intact(seed_env):
        failures.append("data tenant A berubah akibat panggilan tenant B")

    # Kontrol pada seed segar: tanpa sukses 2xx, hijau "404 lintas tenant" bisa palsu.
    user_a, member_a = await principal_with_user(env, world_a.tenant_id, needed)
    control_call = await spec.seed(replace(seed_env, user_id=user_a))
    control = await _send(env, control_call, member_a)
    if not 200 <= control.status_code < 300:
        failures.append(f"kontrol member A → {control.status_code} (wajib 2xx): {control.text}")
        return failures
    if spec.effect is not None and not await spec.effect(seed_env):
        failures.append(f"kontrol member A tidak mengubah apa pun: {control.text[:200]}")

    if spec.foreign is not None:
        failures.extend(await _check_foreign(env, spec.foreign, seed_env, world_b, member_b))
        valid = await spec.foreign(seed_env, seed_env)
        response = await _send(env, valid, member_a)
        if not 200 <= response.status_code < 300:
            failures.append(f"kontrol baris member A → {response.status_code}: {response.text}")

    if spec.cross_tenant == "not_found" and cross.status_code != 404:
        failures.append(f"tenant B → data A: {cross.status_code} (wajib 404)")
    elif spec.cross_tenant == "denied" and cross.status_code not in (403, 404):
        failures.append(f"tenant B → data A: {cross.status_code} (wajib 403/404)")
    elif spec.cross_tenant == "reference_invalid" and cross.status_code != 422:
        failures.append(f"tenant B → data A: {cross.status_code} (wajib 422)")
    elif spec.cross_tenant == "file":
        failures.extend(_check_file(cross, control, call, control_call))
    elif spec.cross_tenant == "own_tenant" and cross.status_code not in (200, 201):
        failures.append(f"tenant B → tenant sendiri: {cross.status_code} (wajib 2xx)")
    elif spec.cross_tenant == "own_tenant":
        failures.extend(await _check_own_tenant(env, spec, cross, world_b))
    elif spec.cross_tenant == "self":
        if not 200 <= cross.status_code < 300:
            failures.append(f"tenant B (rute data-sendiri): {cross.status_code} (wajib 2xx)")
        if spec.intact is None and call.method != "GET":
            failures.append("mode self wajib `intact` (rute non-GET) agar isolasi terbukti")
        leaked = [i for i in (*call.ids, *control_call.ids) if i in cross.text]
        if leaked:
            failures.append("respons B memuat id data tenant A")
    elif spec.cross_tenant == "empty":
        message = _check_empty(cross, control, control_call.ids, call.ids)
        if message:
            failures.append(f"tenant B → data A: {message}")
    return failures
