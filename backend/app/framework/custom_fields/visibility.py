"""Visibilitas/keterubahan field per role (ADR 0014 §7)."""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from app.framework.custom_fields.field_types import FieldSpec


class FieldAudience(Protocol):
    """Subset `AccessContext`: role aktif member dan flag Owner (`grants_all`)."""

    @property
    def role_ids(self) -> frozenset[UUID]: ...

    @property
    def grants_all(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class _NoRoles:
    role_ids: frozenset[UUID] = frozenset()
    grants_all: bool = False


# Pemanggil tanpa role: hanya field yang tidak dibatasi (fail-closed).
NO_ROLES: FieldAudience = _NoRoles()


def is_visible(spec: FieldSpec, audience: FieldAudience) -> bool:
    ids = spec.visible_role_ids
    return audience.grants_all or ids is None or bool(ids & audience.role_ids)


def is_editable(spec: FieldSpec, audience: FieldAudience) -> bool:
    if not is_visible(spec, audience):
        return False
    ids = spec.editable_role_ids
    return audience.grants_all or ids is None or bool(ids & audience.role_ids)
