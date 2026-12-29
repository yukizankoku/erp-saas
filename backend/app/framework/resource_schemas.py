"""Dasar schema Pydantic sumber daya bisnis (ADR 0021): input bersih, patch, baca, dan halaman."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    model_validator,
)

from app.framework.list_query import ListGroup

_CUSTOM_KEY_MAX = 64


def check_text(value: str) -> None:
    """Tolak NUL dan surrogate tak berpasangan (ditolak PostgreSQL → 500 bila lolos)."""
    if "\x00" in value:
        raise ValueError("NUL character is not allowed")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("invalid unicode text") from None


def _check_custom_keys(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """Hanya bentuk key (ikut dipantulkan di `errors[].loc`); isi dinilai `prepare_write`."""
    for key in value or {}:
        if not 1 <= len(key) <= _CUSTOM_KEY_MAX:
            raise ValueError(f"custom_fields keys must be 1-{_CUSTOM_KEY_MAX} characters")
        check_text(key)
    return value


# Kunci tanpa prefix `cf.`; key yang tidak dikirim tidak berubah, `null` mengosongkan (ADR 0014 §5).
CustomFieldsIn = Annotated[dict[str, Any], AfterValidator(_check_custom_keys)]


def _no_float(value: object) -> object:
    if isinstance(value, float):
        raise ValueError("send decimals as text, not as a JSON number")
    return value


# Uang, qty, kurs: teks di JSON dua arah (float tidak pernah masuk, CLAUDE.md butir 5).
DecimalIn = Annotated[Decimal, BeforeValidator(_no_float)]
DecimalStr = Annotated[Decimal, PlainSerializer(lambda v: format(v, "f"), return_type=str)]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CleanInput(StrictInput):
    """Input tulis: field tak dikenal ditolak, teks dipangkas dan diperiksa `check_text`."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    @model_validator(mode="after")
    def _clean_text(self) -> Self:
        for name in self.model_fields_set:
            value = getattr(self, name)
            for item in value if isinstance(value, list | tuple | set | frozenset) else (value,):
                if isinstance(item, str):
                    check_text(item)
        return self


class PatchInput(CleanInput):
    """Field yang tidak dikirim tidak diubah; `null` hanya sah untuk field di `nullable`."""

    nullable: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def _no_null_for_required(self) -> Self:
        for name in self.model_fields_set - self.nullable:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class RecordRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    version: int
    created_at: datetime
    updated_at: datetime
    # Hanya nilai hasil saringan visibilitas (`read_custom_fields`). Alias masuk yang tidak ada di
    # model ORM menjamin kolom `custom_fields` mentah tidak pernah ikut terbaca di sini.
    custom_fields: dict[str, Any] = Field(
        default_factory=dict, validation_alias="visible_custom_fields"
    )


class ListPage(BaseModel):
    """Halaman hasil list (grammar standar, ADR 0019 §3); subclass menambah `items`.

    `total` = hitungan terbatas (maks. 100000); `total_exact=False` bila lebih banyak.
    """

    page: int
    page_size: int
    has_more: bool
    total: int
    total_exact: bool
    groups: list[ListGroup] | None = None
    groups_truncated: bool = False
