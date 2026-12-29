"""Baca member tenant untuk API (#65, CORE-IAM-01/05). Mengubahnya: `services.replace_member_*`.

Admin ber-scope terbatas hanya melihat member yang **seluruh** scope-nya di dalam scope-nya sendiri
(aturan yang sama dengan mengubah, ADR 0008 §9) dan dirinya sendiri; yang lain = tidak ada (404).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.tenancy.scope import DataScope
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordNotFound
from app.framework.list_query import like_pattern
from app.framework.repository import Page
from app.modules.auth.models import User
from app.modules.auth.services import read_photo
from app.modules.iam.access import AccessContext
from app.modules.iam.models import Membership, MembershipRole, MembershipScope, Role
from app.modules.iam.services import MembershipScopeRepository

ACTIVE = "active"


@dataclass(frozen=True, slots=True)
class Viewer:
    """Pemanggil: `scope=None` = tidak dibatasi (Owner atau `scope_all`)."""

    user_id: UUID
    scope: DataScope | None

    @classmethod
    def of(cls, access: AccessContext) -> "Viewer":
        unlimited = access.grants_all or access.scope.all
        return cls(access.user_id, None if unlimited else access.scope)


@dataclass(frozen=True, slots=True)
class Member:
    membership: Membership
    user_id: UUID
    full_name: str
    email: str
    roles: list[Role]
    photo_updated_at: datetime | None


def visible_to(viewer: Viewer) -> sa.ColumnElement[bool]:
    """Cermin SQL dari `services._check_within` (dijaga test kesetaraan)."""
    if viewer.scope is None:
        return sa.true()
    scope, row = viewer.scope, MembershipScope
    outside_unit = sa.case(
        (row.branch_id.is_not(None), row.branch_id.not_in(scope.branch_ids)),
        (row.warehouse_id.is_not(None), row.warehouse_id.not_in(scope.warehouse_ids)),
        else_=sa.true(),
    )
    outside = (
        sa.select(sa.literal(1))
        .where(
            row.tenant_id == Membership.tenant_id,
            row.membership_id == Membership.id,
            row.deleted_at.is_(None),
            row.company_id.not_in(scope.full_companies),
            outside_unit,
        )
        .exists()
    )
    return sa.or_(
        Membership.user_id == viewer.user_id, sa.and_(~Membership.scope_all, sa.not_(outside))
    )


async def _members(
    session: AsyncSession, viewer: Viewer, *criteria: sa.ColumnElement[bool]
) -> sa.Select[Membership, UUID, str, str, datetime | None]:
    """Undangan yang belum diterima tidak punya user, jadi tidak ikut (`invitations.py`)."""
    tenant_id = await ensure_tenant_bound(session)
    # Foto mengikuti akun: yang sudah keluar tidak lagi memperlihatkan fotonya di tenant ini.
    photo_updated_at = sa.case((Membership.status == ACTIVE, User.photo_updated_at))
    return (
        sa.select(Membership, User.id, User.full_name, User.email, photo_updated_at)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.deleted_at.is_(None),
            visible_to(viewer),
            *criteria,
        )
    )


async def roles_of(
    session: AsyncSession, membership_ids: Iterable[UUID], *, contents: bool
) -> dict[UUID, list[Role]]:
    """Role per member; `contents=False` tanpa `permissions` (daftar: array-nya bisa panjang)."""
    tenant_id = await ensure_tenant_bound(session)
    stmt = (
        sa.select(MembershipRole.membership_id, Role)
        .join(Role, sa.and_(Role.tenant_id == tenant_id, Role.id == MembershipRole.role_id))
        .where(
            MembershipRole.tenant_id == tenant_id,
            MembershipRole.membership_id.in_(list(membership_ids)),
            MembershipRole.deleted_at.is_(None),
            Role.deleted_at.is_(None),
        )
        .order_by(sa.func.lower(Role.name), Role.id)
    )
    if not contents:
        columns = (Role.id, Role.name, Role.template_key, Role.grants_all)
        stmt = stmt.options(load_only(*columns, raiseload=True))
    out: dict[UUID, list[Role]] = {}
    for membership_id, role in await session.execute(stmt):
        out.setdefault(membership_id, []).append(role)
    return out


async def list_members(
    session: AsyncSession,
    viewer: Viewer,
    *,
    page: int,
    page_size: int,
    q: str | None = None,
    status: str | None = None,
) -> Page[Member]:
    """Terurut nama lalu email; `q` mencari di nama dan email."""
    criteria: list[sa.ColumnElement[bool]] = []
    if q:
        pattern = like_pattern(q)
        criteria.append(
            sa.or_(
                User.full_name.ilike(pattern, escape="\\"), User.email.ilike(pattern, escape="\\")
            )
        )
    if status is not None:
        criteria.append(Membership.status == status)
    stmt = (
        (await _members(session, viewer, *criteria))
        .order_by(sa.func.lower(User.full_name), User.email)
        .offset((page - 1) * page_size)
        .limit(page_size + 1)
    )
    found = (await session.execute(stmt)).all()
    rows = found[:page_size]
    roles = await roles_of(session, [row[0].id for row in rows], contents=False)
    items = [
        Member(m, uid, name, email, roles.get(m.id, []), photo_at)
        for m, uid, name, email, photo_at in rows
    ]
    return Page(items, page, page_size, has_more=len(found) > page_size)


async def member_photo(session: AsyncSession, viewer: Viewer, membership_id: UUID) -> bytes:
    """Foto akun member aktif; hanya bila membernya sendiri terlihat oleh pemanggil."""
    active = Membership.status == ACTIVE
    stmt = await _members(session, viewer, Membership.id == membership_id, active)
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise RecordNotFound()
    return await read_photo(session, row[1])


async def get_member(
    session: AsyncSession, viewer: Viewer, membership_id: UUID
) -> tuple[Member, Sequence[MembershipScope]]:
    """Satu member beserta baris scope-nya; di luar jangkauan pemanggil = 404."""
    stmt = await _members(session, viewer, Membership.id == membership_id)
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise RecordNotFound()
    membership, user_id, name, email, photo_updated_at = row
    roles = (await roles_of(session, [membership_id], contents=True)).get(membership_id, [])
    scopes = await MembershipScopeRepository(session).for_membership(membership_id)
    return Member(membership, user_id, name, email, roles, photo_updated_at), scopes
