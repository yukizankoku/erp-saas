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
    field_validator,
    model_validator,
)

from app.core.iam.registry import registry
from app.modules.iam.models import MAX_ROLE_PERMISSIONS

MAX_DESCRIPTION = 500


MAX_NAME = 100
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"})
# Tampak kosong tetapi berkategori huruf/tanda/simbol (Hangul filler, CGJ, braille kosong, dll.).
_BLANK = frozenset(
    "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0\U00016fe4\U0001d159"
)


def _hidden(char: str) -> bool:
    return (
        unicodedata.category(char) in _HIDDEN_CATEGORIES
        or char in _BLANK
        or 0xFE00 <= ord(char) <= 0xFE0F  # variation selector
        or 0xE0100 <= ord(char) <= 0xE01EF
    )


def _role_name(value: str) -> str:
    """Nama role satu baris tanpa karakter tersembunyi, dinormalkan NFKC: dua role yang tampak sama
    harus bentrok, agar role tiruan tidak ditugaskan karena keliru."""
    name = " ".join(unicodedata.normalize("NFKC", value).split())  # spasi ganda tampak tunggal
    if any(_hidden(c) for c in (*value, *name)):
        raise ValueError("must not contain control or invisible characters")
    if not 1 <= len(name) <= MAX_NAME:
        raise ValueError(f"must be 1 to {MAX_NAME} characters")
    return name


def _no_control(value: str) -> str:
    if any(unicodedata.category(c) in ("Cc", "Cf") and c != "\n" for c in value):
        raise ValueError("must not contain control characters")
    return value


def _registered(value: str) -> str:
    if not registry.is_registered(value):
        raise ValueError("unknown permission code")
    return value


RoleName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NAME),
    AfterValidator(_role_name),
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

    @field_validator("permissions")
    @classmethod
    def _drop_stale(cls, value: list[str]) -> list[str]:
        """Kode usang tidak memberi hak dan akan ditolak bila dikirim balik lewat PATCH."""
        return [code for code in value if registry.is_registered(code)]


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
