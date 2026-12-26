"""Otorisasi request: `require_permission`, `AccessContext`, penanda rute (ADR 0008 §5).

Urutan (PRD §6.8): autentikasi → tenant → permission → company. Modul bisnis hanya mengimpor
modul ini (dan registry permission). Keanggotaan aktif dicek ulang setiap request (hasil di-cache
di `request.state` hanya selama request), sehingga penonaktifan member berlaku seketika.
"""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, Header, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.iam.markers import (
    ALLOW_ARCHIVED,
    ALLOW_READ_ONLY,
    MEMBER,
    PERMISSION,
    PLAN_MODE_ATTR,
    authenticated_only,
    mark,
    public_endpoint,
)
from app.core.iam.registry import registry
from app.core.plans.service import ARCHIVED_STATUSES, WRITABLE_STATUSES, EntitlementService
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import (
    CompanyAccessDenied,
    CompanyRequired,
    InvalidInput,
    PermissionDenied,
    PlanReadOnly,
    TenantAccessDenied,
    TenantNotSelected,
)
from app.modules import registry as _permissions  # noqa: F401  (registry lengkap sebelum route)
from app.modules.auth.controllers import CurrentPrincipal
from app.modules.auth.services import Principal

__all__ = [
    "AccessContext",
    "authenticated_only",
    "match_active_company",
    "public_endpoint",
    "require_member",
    "require_permission",
]

CompanyMode = Literal["required", "optional", "none"]
_GRANT_STATE = "iam_grant"

# Satu query: member aktif + tenant aktif + gabungan role (bool_or grants_all, array_agg DISTINCT
# permission lewat LATERAL unnest) + baris scope. `tenant_id` eksplisit di setiap predikat (selain
# RLS) karena statement `text()` tidak melewati filter ORM.
_GRANT_SQL = text(
    """
    SELECT m.id AS membership_id,
           m.scope_all AS scope_all,
           COALESCE((
             SELECT bool_or(r.grants_all)
             FROM iam_membership_roles mr
             JOIN iam_roles r ON r.tenant_id = mr.tenant_id AND r.id = mr.role_id
             WHERE mr.tenant_id = m.tenant_id AND mr.membership_id = m.id
               AND mr.deleted_at IS NULL AND r.deleted_at IS NULL
           ), false) AS grants_all,
           COALESCE((
             SELECT array_agg(DISTINCT r.id)
             FROM iam_membership_roles mr
             JOIN iam_roles r ON r.tenant_id = mr.tenant_id AND r.id = mr.role_id
             WHERE mr.tenant_id = m.tenant_id AND mr.membership_id = m.id
               AND mr.deleted_at IS NULL AND r.deleted_at IS NULL
           ), ARRAY[]::uuid[]) AS role_ids,
           COALESCE((
             SELECT array_agg(DISTINCT p)
             FROM iam_membership_roles mr
             JOIN iam_roles r ON r.tenant_id = mr.tenant_id AND r.id = mr.role_id
             CROSS JOIN LATERAL unnest(r.permissions) AS p
             WHERE mr.tenant_id = m.tenant_id AND mr.membership_id = m.id
               AND mr.deleted_at IS NULL AND r.deleted_at IS NULL
           ), ARRAY[]::text[]) AS permissions,
           COALESCE((
             SELECT jsonb_agg(jsonb_build_array(s.company_id, s.branch_id, s.warehouse_id))
             FROM iam_membership_scopes s
             WHERE s.tenant_id = m.tenant_id AND s.membership_id = m.id AND s.deleted_at IS NULL
           ), '[]'::jsonb) AS scopes
    FROM iam_memberships m
    JOIN tenants t ON t.id = m.tenant_id AND t.status = 'active'
    WHERE m.tenant_id = :tenant_id AND m.user_id = :user_id
      AND m.status = 'active' AND m.deleted_at IS NULL
    """
)
_COMPANY_SQL = text(
    "SELECT 1 FROM companies WHERE tenant_id = :tenant_id AND id = :company_id "
    "AND deleted_at IS NULL"
)


@dataclass(frozen=True, slots=True)
class AccessContext:
    user_id: UUID
    tenant_id: UUID
    membership_id: UUID
    company_id: UUID | None
    permissions: frozenset[str]
    scope: DataScope
    # Role aktif member (visibilitas field kustom, ADR 0014 §7); Owner (`grants_all`) melihat semua.
    role_ids: frozenset[UUID] = frozenset()
    grants_all: bool = False


@dataclass(frozen=True, slots=True)
class _Grant:
    user_id: UUID
    tenant_id: UUID
    membership_id: UUID
    permissions: frozenset[str]
    scope: DataScope
    role_ids: frozenset[UUID] = frozenset()
    grants_all: bool = False


async def _load_grant(request: Request, session: AsyncSession, principal: Principal) -> _Grant:
    if principal.tenant_id is None:
        raise TenantNotSelected()
    tenant_id = principal.tenant_id
    cached: _Grant | None = getattr(request.state, _GRANT_STATE, None)
    if cached is not None and cached.tenant_id == tenant_id and cached.user_id == principal.user_id:
        return cached
    with tenant_context(tenant_id, user_id=principal.user_id):
        await ensure_tenant_bound(session)
        row = (
            (
                await session.execute(
                    _GRANT_SQL, {"tenant_id": tenant_id, "user_id": principal.user_id}
                )
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise TenantAccessDenied()
    # Kode yang tidak lagi terdaftar diabaikan (tidak memberi akses); Owner = semua yang terdaftar.
    permissions = (
        registry.codes()
        if row["grants_all"]
        else frozenset(p for p in row["permissions"] if registry.is_registered(p))
    )
    scope = DataScope.from_rows(
        ((UUID(c), UUID(b) if b else None, UUID(w) if w else None) for c, b, w in row["scopes"]),
        scope_all=row["scope_all"],
    )
    grant = _Grant(
        principal.user_id,
        tenant_id,
        row["membership_id"],
        permissions,
        scope,
        frozenset(row["role_ids"]),
        bool(row["grants_all"]),
    )
    setattr(request.state, _GRANT_STATE, grant)
    return grant


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


async def _enforce_plan_mode(request: Request, session: AsyncSession, grant: _Grant) -> None:
    """Mode baca-saja paket (ADR 0020 §6) untuk semua rute bertenant.

    `trial`/`active` → bebas. `read_only` (termasuk trial habis & fail-closed tanpa paket) → hanya
    metode aman, kecuali endpoint bertanda `allow_when_read_only`. `archived`/`purge_pending` →
    hanya endpoint bertanda `allow_when_archived` (halaman paket, export). Penanda dibaca dari
    endpoint rute yang cocok; rute baru tanpa penanda = fail-closed.
    """
    with tenant_context(grant.tenant_id, user_id=grant.user_id):
        status = (await EntitlementService(session).current()).status
    if status in WRITABLE_STATUSES:
        return
    endpoint = getattr(request.scope.get("route"), "endpoint", None)
    allowed = getattr(endpoint, PLAN_MODE_ATTR, None)
    if allowed == ALLOW_ARCHIVED:
        return
    if status not in ARCHIVED_STATUSES and (
        request.method in _SAFE_METHODS or allowed == ALLOW_READ_ONLY
    ):
        return
    raise PlanReadOnly()


async def _resolve_company(
    session: AsyncSession, grant: _Grant, header: str | None, mode: CompanyMode
) -> UUID | None:
    if mode == "none":
        return None
    if header is None:
        if mode == "required":
            raise CompanyRequired()
        return None
    try:
        company_id = UUID(header)
    except ValueError:
        raise CompanyAccessDenied() from None
    if not grant.scope.can_access_company(company_id):
        raise CompanyAccessDenied()
    with tenant_context(grant.tenant_id, user_id=grant.user_id):
        await ensure_tenant_bound(session)
        found = await session.execute(
            _COMPANY_SQL, {"tenant_id": grant.tenant_id, "company_id": company_id}
        )
    if found.first() is None:
        raise CompanyAccessDenied()
    return company_id


def match_active_company(access: AccessContext, company_id: UUID) -> None:
    """`X-Company-Id` aktif → data baru wajib di company itu (konsisten dengan lookup)."""
    if access.company_id is not None and access.company_id != company_id:
        raise InvalidInput()


def require_permission(
    code: str, *, company: CompanyMode = "optional"
) -> Callable[..., AsyncIterator[AccessContext]]:
    """Dependency otorisasi, mis. `Annotated[AccessContext, Depends(require_permission(code))]`.

    Kode divalidasi terhadap registry saat deklarasi route (impor), bukan saat request.
    """
    if not registry.is_registered(code):
        raise ValueError(f"permission code is not registered: {code!r}")

    async def dependency(
        request: Request,
        principal: CurrentPrincipal,
        session: Annotated[AsyncSession, Depends(get_session)],
        x_company_id: Annotated[str | None, Header(alias="X-Company-Id")] = None,
    ) -> AsyncIterator[AccessContext]:
        grant = await _load_grant(request, session, principal)
        # Permission sebelum company: user tanpa izin tidak bisa menguji keberadaan company.
        if code not in grant.permissions:
            raise PermissionDenied()
        await _enforce_plan_mode(request, session, grant)
        company_id = await _resolve_company(session, grant, x_company_id, company)
        with tenant_context(
            grant.tenant_id, user_id=grant.user_id, company_id=company_id, scope=grant.scope
        ):
            yield AccessContext(
                user_id=grant.user_id,
                tenant_id=grant.tenant_id,
                membership_id=grant.membership_id,
                company_id=company_id,
                permissions=grant.permissions,
                scope=grant.scope,
                role_ids=grant.role_ids,
                grants_all=grant.grants_all,
            )

    # Generator async: berjalan di task yang sama dengan endpoint (contextvar tersedia).
    mark(dependency, PERMISSION, code)
    return dependency


def require_member(
    *, company: CompanyMode = "optional"
) -> Callable[..., AsyncIterator[AccessContext]]:
    """Dependency untuk rute yang cukup butuh keanggotaan tenant aktif (tanpa kode permission).

    Mis. menu navigasi: isinya sudah disaring oleh permission user (`AccessContext.permissions`),
    jadi tidak ada permission khusus. Alur, konteks tenant/company, dan fail-closed identik dengan
    `require_permission`; penanda akses = `member` (isolasi dijaga RLS + test khusus,
    bukan `IsolationSpec` mode tenant karena tak ada permission yang bisa ditolak).
    """

    async def dependency(
        request: Request,
        principal: CurrentPrincipal,
        session: Annotated[AsyncSession, Depends(get_session)],
        x_company_id: Annotated[str | None, Header(alias="X-Company-Id")] = None,
    ) -> AsyncIterator[AccessContext]:
        grant = await _load_grant(request, session, principal)
        await _enforce_plan_mode(request, session, grant)
        company_id = await _resolve_company(session, grant, x_company_id, company)
        with tenant_context(
            grant.tenant_id, user_id=grant.user_id, company_id=company_id, scope=grant.scope
        ):
            yield AccessContext(
                user_id=grant.user_id,
                tenant_id=grant.tenant_id,
                membership_id=grant.membership_id,
                company_id=company_id,
                permissions=grant.permissions,
                scope=grant.scope,
                # Visibilitas field kustom per role (meta, #192): dulu kosong di rute member.
                role_ids=grant.role_ids,
                grants_all=grant.grants_all,
            )

    mark(dependency, MEMBER)
    return dependency
