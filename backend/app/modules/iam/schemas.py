"""Schema API role & permission (#65, ADR 0008 §9)."""

import unicodedata
from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.core.iam.registry import registry
from app.modules.iam.models import MAX_ROLE_PERMISSIONS

MAX_DESCRIPTION = 500


def _one_line(value: str) -> str:
    """Tolak karakter kontrol & format (NUL, baris baru, pembalik arah teks) pada nama role."""
    if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in value):
        raise ValueError("must not contain control characters")
    return value


def _no_control(value: str) -> str:
    if any(unicodedata.category(c) == "Cc" and c != "\n" for c in value):
        raise ValueError("must not contain control characters")
    return value


def _registered(value: str) -> str:
    if not registry.is_registered(value):
        raise ValueError("unknown permission code")
    return value


RoleName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    AfterValidator(_one_line),
]
Description = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=MAX_DESCRIPTION),
    AfterValidator(_no_control),
]
Permissions = Annotated[
    list[Annotated[str, StringConstraints(max_length=100), AfterValidator(_registered)]],
    Field(max_length=MAX_ROLE_PERMISSIONS),
]


class RoleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: RoleName
    description: Description = ""
    permissions: Permissions = []


class RoleUpdate(BaseModel):
    """PATCH: field yang tidak dikirim tidak berubah; `permissions` mengganti seluruh daftar."""

    model_config = ConfigDict(extra="forbid")

    name: RoleName | None = None
    description: Description | None = None
    permissions: Permissions | None = None

    @model_validator(mode="after")
    def _no_explicit_null(self) -> Self:
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("fields must not be null")
        return self


class RoleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str
    template_key: str | None
    # Owner: semua permission, termasuk modul baru; `permissions` kosong dan tak dapat diubah.
    grants_all: bool
    permissions: list[str]
    updated_at: datetime
    version: int


class RolePage(BaseModel):
    items: list[RoleRead]
    page: int
    page_size: int
    has_more: bool


class PermissionMenu(BaseModel):
    module: str
    menu: str
    label_key: str
    actions: list[str]
