"""Layanan aktivasi modul + menu dinamis (CORE-MOD-02/03, ADR 0012).

Resolusi: core selalu aktif; selain itu baris level tenant harus `enabled` (default nonaktif) dan
modulnya ada di allowlist paket (port `Entitlements`, ADR 0020 §4); baris company hanya bisa
menonaktifkan lebih lanjut. Service tidak commit (transaksi pemanggil).
"""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.modules.manifest import MenuItem
from app.core.modules.registry import ModuleRegistry
from app.core.plans.service import EntitlementService
from app.core.ports.entitlements import Entitlements
from app.core.tenancy.context import get_context, require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import (
    CompanyAccessDenied,
    PermissionDenied,
    PlanLimitExceeded,
    ScopeDenied,
)
from app.framework.repository import TenantRepository
from app.modules.enablement.errors import (
    ModuleCoreImmutable,
    ModuleDependencyMissing,
    ModuleInUse,
    ModuleTenantDisabled,
    ModuleUnknown,
)
from app.modules.enablement.models import TenantModule
from app.modules.enablement.permissions import MODULES_CONFIGURE


@dataclass(frozen=True, slots=True)
class MenuNode:
    key: str
    label: str
    module: str
    icon: str
    order: int
    route: str | None
    children: tuple["MenuNode", ...] = ()
    model: str | None = None


def resolve_enabled(
    registry: ModuleRegistry,
    rows: Iterable[TenantModule],
    company_id: UUID | None,
    *,
    allowed: frozenset[str],
    strict_unscoped: bool = False,
) -> frozenset[str]:
    """Aturan resolusi murni (tanpa I/O): core + (tenant aktif ∩ `allowed`) - company nonaktif.

    `allowed` = allowlist modul non-core paket; core selalu aktif. Baris di luar allowlist tetap
    tersimpan, hanya tak berlaku (downgrade tak menghapus, upgrade mengembalikan).

    Hasil ditutup transitif atas dependensi: modul yang dependensinya tak aktif ikut nonaktif.
    `strict_unscoped` (fail-closed, dipakai penjaga rute): tanpa company terpilih, modul yang
    dinonaktifkan di company mana pun pada tenant dianggap nonaktif.
    """
    enabled = set(registry.core_keys())
    company_off: set[str] = set()
    known = registry.keys()
    for row in rows:
        if row.module_key not in known:
            continue  # baris modul yang sudah tak terdaftar diabaikan
        if row.company_id is None:
            if row.enabled and row.module_key in allowed:
                enabled.add(row.module_key)
        elif not row.enabled and (
            row.company_id == company_id if company_id is not None else strict_unscoped
        ):
            company_off.add(row.module_key)
    result = enabled - company_off
    changed = True
    while changed:  # penutupan dependensi (graf asiklik; berhenti saat stabil)
        dropped = {
            k
            for k in result
            if (m := registry.get(k)) is not None and not set(m.depends_on) <= result
        }
        result -= dropped
        changed = bool(dropped)
    return frozenset(result)


class ModuleRepository(TenantRepository[TenantModule]):
    model = TenantModule

    async def all_rows(self) -> list[TenantModule]:
        await ensure_tenant_bound(self.session)
        stmt = self.select().execution_options(populate_existing=True)
        return list((await self.session.scalars(stmt)).all())


class ModuleService:
    def __init__(
        self,
        session: AsyncSession,
        registry: ModuleRegistry | None = None,
        *,
        entitlements: Entitlements | None = None,
    ) -> None:
        if registry is None:
            from app.modules.registry import module_registry

            registry = module_registry
        self.session = session
        self.registry = registry
        self.rows = ModuleRepository(session)
        self.entitlements = entitlements or EntitlementService(session, registry=registry)

    async def _allowed(self, rows: list[TenantModule]) -> frozenset[str]:
        """Allowlist paket; tak perlu membaca paket bila tak ada modul non-core yang dinyalakan."""
        non_core = self.registry.keys() - self.registry.core_keys()
        if not any(r.enabled and r.company_id is None and r.module_key in non_core for r in rows):
            return frozenset()
        return await self.entitlements.allowed_modules()

    async def enabled_modules(
        self, company_id: UUID | None = None, *, strict_unscoped: bool = False
    ) -> frozenset[str]:
        rows = await self.rows.all_rows()
        return resolve_enabled(
            self.registry,
            rows,
            company_id,
            allowed=await self._allowed(rows),
            strict_unscoped=strict_unscoped,
        )

    async def set_enabled(
        self,
        module_key: str,
        enabled: bool,
        company_id: UUID | None = None,
        *,
        permissions: Collection[str],
    ) -> TenantModule | None:
        """Aktif/nonaktifkan modul (audit otomatis lewat BaseRecord).

        `permissions` = permission pemanggil dari `AccessContext` (jangan literal); wajib memuat
        `core.modules.configure` (defense in depth selain controller). `company_id` wajib berada
        di `DataScope` konteks — tanpa scope ditolak (fail-closed).
        """
        if MODULES_CONFIGURE not in permissions:
            raise PermissionDenied()
        ctx = get_context()
        scope = ctx.scope if ctx is not None else None
        # Tulis tingkat tenant = scope_all; tingkat company = scope penuh company (bukan hanya
        # cabang/gudang), fail-closed tanpa scope (seperti `_require_full_company` di org).
        if scope is None or not (
            scope.all if company_id is None else (scope.all or company_id in scope.full_companies)
        ):
            raise CompanyAccessDenied() if company_id is not None else ScopeDenied()
        if company_id is not None:
            # Tak ada / terhapus = sama dengan di luar scope (tanpa oracle, tanpa 422 FK).
            await ensure_tenant_bound(self.session)
            found = await self.session.execute(
                sa.text(
                    "SELECT 1 FROM companies WHERE tenant_id = :t AND id = :c "
                    "AND deleted_at IS NULL"
                ),
                {"t": require_tenant_id(), "c": company_id},
            )
            if found.first() is None:
                raise CompanyAccessDenied()
        manifest = self.registry.get(module_key)
        if manifest is None:
            raise ModuleUnknown()
        if manifest.core:
            raise ModuleCoreImmutable()
        tenant_id = require_tenant_id()
        await ensure_tenant_bound(self.session)
        # Serialisasi perubahan per tenant agar invarian dependensi tak dilanggar balapan.
        await self.session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"tenant_modules:{tenant_id}"},
        )
        rows = await self.rows.all_rows()
        allowed = await self.entitlements.allowed_modules()
        tenant_on = resolve_enabled(self.registry, rows, None, allowed=allowed)
        if enabled and module_key not in allowed:
            # Penonaktifan selalu boleh; hanya penyalaan yang dibatasi paket (ADR 0020 §6).
            raise PlanLimitExceeded(
                "modules",
                limit=len(allowed),
                current=len(tenant_on - self.registry.core_keys()),
                module=module_key,
            )
        if company_id is not None:
            if enabled and module_key not in tenant_on:
                raise ModuleTenantDisabled()  # company tak bisa mengaktifkan melampaui tenant
            scope_on = resolve_enabled(self.registry, rows, company_id, allowed=allowed)
        else:
            scope_on = tenant_on
        if enabled:
            if not set(manifest.depends_on) <= scope_on:
                raise ModuleDependencyMissing()
        elif self.registry.dependents_of(module_key) & scope_on:
            raise ModuleInUse()
        current = next(
            (r for r in rows if r.module_key == module_key and r.company_id == company_id),
            None,
        )
        if current is None:
            return await self.rows.create(
                {"module_key": module_key, "company_id": company_id, "enabled": enabled}
            )
        if current.enabled == enabled:
            return current
        return await self.rows.update(
            current.id, {"enabled": enabled}, expected_version=current.version
        )

    async def states(self, company_id: UUID | None = None) -> tuple[frozenset[str], frozenset[str]]:
        """(aktif di level tenant, aktif efektif di `company_id` atau level tenant bila None)."""
        rows = await self.rows.all_rows()
        allowed = await self._allowed(rows)
        tenant_on = resolve_enabled(self.registry, rows, None, allowed=allowed)
        if company_id is None:
            return tenant_on, tenant_on
        return tenant_on, resolve_enabled(self.registry, rows, company_id, allowed=allowed)

    async def menu_for(
        self,
        permissions: Collection[str],
        company_id: UUID | None = None,
        *,
        strict_unscoped: bool = False,
    ) -> list[MenuNode]:
        """Menu: modul aktif ∩ item yang permission `view`-nya dimiliki atau yang
        terbuka bagi setiap anggota; grup kosong dibuang.

        `strict_unscoped` = semantik fail-closed `require_module` (tanpa company terpilih, modul
        yang dinonaktifkan di company mana pun tersembunyi); dipakai endpoint HTTP.
        """
        enabled = await self.enabled_modules(company_id, strict_unscoped=strict_unscoped)
        return build_menu(self.registry, enabled, permissions)


async def module_enabled(
    session: AsyncSession, key: str | None, *, company_id: UUID | None = None
) -> bool:
    """Modul pemilik data aktif di `company_id` (perusahaan pemilik datanya) atau, bila kosong, di
    konteks ini; modul core dan data tanpa modul selalu aktif."""
    from app.modules.registry import module_registry  # lokal: impor melingkar

    manifest = module_registry.get(key) if key else None
    if manifest is None or manifest.core:
        return True
    ctx = get_context()
    return key in await ModuleService(session, module_registry).enabled_modules(
        company_id or (ctx.company_id if ctx else None), strict_unscoped=True
    )


def build_menu(
    registry: ModuleRegistry, enabled: Collection[str], permissions: Collection[str]
) -> list[MenuNode]:
    def build(items: Iterable[MenuItem], module: str, icon: str) -> list[MenuNode]:
        nodes: list[MenuNode] = []
        for item in sorted(items, key=lambda i: (i.order, i.key)):
            if item.children:
                children = tuple(build(item.children, module, icon))
                if not children:
                    continue  # grup tanpa anak terlihat disembunyikan
                nodes.append(
                    MenuNode(item.key, item.label, module, icon, item.order, None, children)
                )
            elif item.everyone or item.permission in permissions:
                nodes.append(
                    MenuNode(
                        item.key,
                        item.label,
                        module,
                        icon,
                        item.order,
                        item.route,
                        model=item.model,
                    )
                )
        return nodes

    roots: list[MenuNode] = []
    for manifest in registry.manifests():
        if manifest.key in enabled:
            roots.extend(build(manifest.menu, manifest.key, manifest.icon))
    return sorted(roots, key=lambda n: (n.order, n.key))
