"""Service IAM minimal tanpa API (bagian A; API & pengaman bagian B). ADR 0008 §9.

Setiap perubahan ditulis ke `security_events` (append-only) di transaksi yang sama; `tenant_id`
ada di `details` (tabel global tidak punya kolom tenant). `user_id` = aktor. Dipanggil dalam
`tenant_context`; service tidak commit (transaksi milik pemanggil).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.iam.registry import registry
from app.core.tenancy.context import require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordNotFound
from app.framework.repository import TenantRepository
from app.modules.auth.models import SecurityEvent
from app.modules.iam.models import (
    MEMBERSHIP_STATUSES,
    Membership,
    MembershipRole,
    MembershipScope,
    Role,
)

MAX_LIST = 200


class MembershipRepository(TenantRepository[Membership]):
    model = Membership


class RoleRepository(TenantRepository[Role]):
    model = Role

    async def templates(self) -> dict[str, Role]:
        """Role template yang sudah terpasang, per `template_key`."""
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(Role.template_key.is_not(None))
        return {
            r.template_key: r for r in (await self.session.scalars(stmt)).all() if r.template_key
        }


class MembershipRoleRepository(TenantRepository[MembershipRole]):
    model = MembershipRole

    async def for_membership(self, membership_id: UUID) -> list[MembershipRole]:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(MembershipRole.membership_id == membership_id)
        return list((await self.session.scalars(stmt)).all())


class MembershipScopeRepository(TenantRepository[MembershipScope]):
    model = MembershipScope

    async def for_membership(self, membership_id: UUID) -> list[MembershipScope]:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(MembershipScope.membership_id == membership_id)
        return list((await self.session.scalars(stmt)).all())


@dataclass(frozen=True, slots=True)
class ScopeSpec:
    """Satu target scope: company (seluruhnya), atau satu cabang, atau satu gudang."""

    company_id: UUID
    branch_id: UUID | None = None
    warehouse_id: UUID | None = None

    def as_json(self) -> list[str | None]:
        return [str(x) if x is not None else None for x in self.key()]

    def key(self) -> tuple[UUID, UUID | None, UUID | None]:
        return (self.company_id, self.branch_id, self.warehouse_id)


def audit(
    session: AsyncSession, event_type: str, actor_id: UUID | None, details: dict[str, Any]
) -> None:
    """Tulis `security_events` (transaksi pemanggil); `tenant_id` konteks selalu ikut."""
    session.add(
        SecurityEvent(
            event_type=event_type,
            user_id=actor_id,
            details={"tenant_id": str(require_tenant_id()), **details},
        )
    )


def _ids(values: Iterable[UUID]) -> list[str]:
    return sorted(str(v) for v in values)


async def create_membership(
    session: AsyncSession,
    *,
    user_id: UUID,
    scope_all: bool = False,
    role_ids: Iterable[UUID] = (),
) -> Membership:
    """Keanggotaan aktif (audit oleh pemanggil: provisioning / undangan bagian B)."""
    membership = await MembershipRepository(session).create(
        {"user_id": user_id, "status": "active", "scope_all": scope_all}
    )
    for role_id in dict.fromkeys(role_ids):
        await MembershipRoleRepository(session).create(
            {"membership_id": membership.id, "role_id": role_id}
        )
    return membership


async def set_role_permissions(
    session: AsyncSession, *, actor_id: UUID | None, role_id: UUID, permissions: Iterable[str]
) -> Role:
    """Ganti permission role. Kode tak terdaftar → ValueError; kode lama yang usang ikut dibuang."""
    new = sorted(set(permissions))
    unknown = [code for code in new if not registry.is_registered(code)]
    if unknown:
        raise ValueError(f"unregistered permission codes: {unknown}")
    repo = RoleRepository(session)
    role = await repo.get(role_id)
    if role is None:
        raise RecordNotFound()
    if role.grants_all:
        raise ValueError("a grants_all role has no editable permission list")
    old = set(role.permissions)
    updated = await repo.update(role_id, {"permissions": new}, expected_version=role.version)
    added, removed = sorted(set(new) - old), sorted(old - set(new))
    audit(
        session,
        "iam.role.permissions_changed",
        actor_id,
        {"role_id": str(role_id), "added": added, "removed": removed},
    )
    return updated


async def assign_roles(
    session: AsyncSession, *, actor_id: UUID | None, membership_id: UUID, role_ids: Iterable[UUID]
) -> None:
    """Ganti seluruh role member dengan `role_ids` (diff ditambah/dilepas)."""
    if await MembershipRepository(session).get(membership_id) is None:
        raise RecordNotFound()
    repo = MembershipRoleRepository(session)
    wanted = set(role_ids)
    current = {mr.role_id: mr for mr in await repo.for_membership(membership_id)}
    for role_id in sorted(wanted - current.keys()):
        await repo.create({"membership_id": membership_id, "role_id": role_id})
    for role_id in sorted(current.keys() - wanted):
        await repo.soft_delete(current[role_id].id, expected_version=current[role_id].version)
    added, removed = wanted - current.keys(), current.keys() - wanted
    if added or removed:
        audit(
            session,
            "iam.member.roles_changed",
            actor_id,
            {
                "membership_id": str(membership_id),
                "added_role_ids": _ids(added),
                "removed_role_ids": _ids(removed),
            },
        )


async def set_scopes(
    session: AsyncSession,
    *,
    actor_id: UUID | None,
    membership_id: UUID,
    scopes: Iterable[ScopeSpec],
    scope_all: bool | None = None,
) -> None:
    """Ganti baris scope member (dan opsional `scope_all`); audit memuat sebelum/sesudah."""
    members = MembershipRepository(session)
    membership = await members.get(membership_id)
    if membership is None:
        raise RecordNotFound()
    repo = MembershipScopeRepository(session)
    wanted = {spec.key(): spec for spec in scopes}
    current = {
        (s.company_id, s.branch_id, s.warehouse_id): s
        for s in await repo.for_membership(membership_id)
    }
    for key in sorted(wanted.keys() - current.keys(), key=str):
        spec = wanted[key]
        await repo.create(
            {
                "membership_id": membership_id,
                "company_id": spec.company_id,
                "branch_id": spec.branch_id,
                "warehouse_id": spec.warehouse_id,
            }
        )
    for key in sorted(current.keys() - wanted.keys(), key=str):
        await repo.soft_delete(current[key].id, expected_version=current[key].version)
    before_all = membership.scope_all
    if scope_all is not None and scope_all != before_all:
        await members.update(
            membership_id, {"scope_all": scope_all}, expected_version=membership.version
        )
    after_all = before_all if scope_all is None else scope_all
    if wanted.keys() != current.keys() or after_all != before_all:
        audit(
            session,
            "iam.member.scopes_changed",
            actor_id,
            {
                "membership_id": str(membership_id),
                "before": {
                    "scope_all": before_all,
                    "scopes": sorted((ScopeSpec(*k).as_json() for k in current), key=str),
                },
                "after": {
                    "scope_all": after_all,
                    "scopes": sorted((ScopeSpec(*k).as_json() for k in wanted), key=str),
                },
            },
        )


async def set_member_status(
    session: AsyncSession, *, actor_id: UUID | None, membership_id: UUID, status: str
) -> Membership:
    if status not in MEMBERSHIP_STATUSES:
        raise ValueError(f"invalid membership status: {status!r}")
    repo = MembershipRepository(session)
    membership = await repo.get(membership_id)
    if membership is None:
        raise RecordNotFound()
    before = membership.status
    if before == status:
        return membership
    updated = await repo.update(
        membership_id, {"status": status}, expected_version=membership.version
    )
    audit(
        session,
        "iam.member.status_changed",
        actor_id,
        {"membership_id": str(membership_id), "from": before, "to": status},
    )
    return updated
