"""Resolver approver per `approver_type` (ADR 0018 §4). Dievaluasi SAAT AKSI, bukan saat submit.

`user` & `role` terdaftar di bagian A. `position`/`supervisor` belum punya resolver (modul HR kelak
mendaftarkannya lewat `register_resolver` tanpa migrasi): publish ditolak 422; tanpa fallback diam.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.iam.services import active_user_of_membership, members_with_role


@dataclass(frozen=True, slots=True)
class DocScope:
    """Dimensi scope dokumen: approver wajib bisa melihat dokumen ini (company penuh / cabang)."""

    company_id: UUID | None
    branch_id: UUID | None = None
    warehouse_id: UUID | None = None


# (session, level snapshot, scope dokumen) -> user_id approver yang sah saat ini
Resolver = Callable[[AsyncSession, Mapping[str, Any], DocScope], Awaitable[set[UUID]]]

_RESOLVERS: dict[str, Resolver] = {}


def register_resolver(approver_type: str, resolver: Resolver) -> None:
    _RESOLVERS[approver_type] = resolver


def is_available(approver_type: str) -> bool:
    return approver_type in _RESOLVERS


async def resolve_approvers(
    session: AsyncSession, level: Mapping[str, Any], scope: DocScope
) -> set[UUID]:
    resolver = _RESOLVERS.get(str(level.get("approver_type")))
    if resolver is None:
        return set()  # tanpa resolver = tanpa approver sah (tidak ada fallback)
    return await resolver(session, level, scope)


async def _user(session: AsyncSession, level: Mapping[str, Any], scope: DocScope) -> set[UUID]:
    user_id = await active_user_of_membership(
        session,
        UUID(str(level["membership_id"])),
        company_id=scope.company_id,
        branch_id=scope.branch_id,
        warehouse_id=scope.warehouse_id,
    )
    return {user_id} if user_id is not None else set()


async def _role(session: AsyncSession, level: Mapping[str, Any], scope: DocScope) -> set[UUID]:
    return await members_with_role(
        session,
        UUID(str(level["role_id"])),
        company_id=scope.company_id,
        branch_id=scope.branch_id,
        warehouse_id=scope.warehouse_id,
    )


register_resolver("user", _user)
register_resolver("role", _role)
