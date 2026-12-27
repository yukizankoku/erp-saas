"""Schema Pydantic modul org (dipakai controller di bagian B) + validator murni."""

import json
import re
from datetime import datetime
from functools import lru_cache
from typing import Annotated, Any, ClassVar, Literal, Self
from uuid import UUID
from zoneinfo import available_timezones

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.framework.attachments.schemas import UploadTarget
from app.framework.list_query import ListGroup
from app.modules.org.logo import LOGO_MAX_BYTES

_NPWP_SEPARATORS = re.compile(r"[.\-\s]")
_CURRENCY = re.compile(r"[A-Z]{3}")


def normalize_npwp(value: str | None) -> str | None:
    """NPWP 15/16 digit; titik/strip/spasi diterima di input, disimpan sebagai digit saja."""
    if value is None:
        return None
    digits = _NPWP_SEPARATORS.sub("", value)
    if not (digits.isascii() and digits.isdigit() and len(digits) in (15, 16)):
        raise ValueError("NPWP must be 15 or 16 digits")
    return digits


# Kunci yang ada di basis data zona host tetapi bukan zona IANA yang bermakna untuk company/branch.
_HOST_ONLY_ZONES = frozenset({"localtime", "posixrules", "Factory"})
_HOST_ONLY_PREFIXES = ("posix/", "right/")


@lru_cache(maxsize=1)
def _iana_zones() -> frozenset[str]:
    return frozenset(
        z
        for z in available_timezones()
        if z not in _HOST_ONLY_ZONES and not z.startswith(_HOST_ONLY_PREFIXES)
    )


def validate_timezone(value: str | None) -> str | None:
    """Nama zona IANA dari `zoneinfo.available_timezones()`, tanpa kunci lokal host
    (`localtime`, `posixrules`, `Factory`, `posix/…`, `right/…`)."""
    if value is None:
        return None
    if len(value) > 64 or value not in _iana_zones():
        raise ValueError(f"unknown IANA timezone: {value[:64]!r}")
    return value


def validate_currency(value: str) -> str:
    """Format ISO 4217 (3 huruf kapital). Daftar kode resmi tidak dicek (format saja)."""
    code = value.strip().upper()
    if not _CURRENCY.fullmatch(code):
        raise ValueError("currency must be a 3-letter ISO 4217 code")
    return code


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Validated(_Strict):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    @model_validator(mode="after")
    def _clean_text(self) -> Self:
        for name in self.model_fields_set:
            value = getattr(self, name)
            if isinstance(value, str):
                _check_text(value)
        return self

    @field_validator("npwp", check_fields=False)
    @classmethod
    def _npwp(cls, v: str | None) -> str | None:
        return normalize_npwp(v)

    @field_validator("timezone", check_fields=False)
    @classmethod
    def _timezone(cls, v: str | None) -> str | None:
        return validate_timezone(v)

    @field_validator("functional_currency", check_fields=False)
    @classmethod
    def _currency(cls, v: str | None) -> str | None:
        return None if v is None else validate_currency(v)


_CUSTOM_KEY_MAX = 64


def _check_custom_keys(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """Hanya bentuk key (ikut dipantulkan di `errors[].loc`); isi dinilai `prepare_write`."""
    for key in value or {}:
        if not 1 <= len(key) <= _CUSTOM_KEY_MAX:
            raise ValueError(f"custom_fields keys must be 1-{_CUSTOM_KEY_MAX} characters")
        _check_text(key)
    return value


# Kunci tanpa prefix `cf.`; key yang tidak dikirim tidak berubah, `null` mengosongkan (ADR 0014 §5).
CustomFieldsIn = Annotated[dict[str, Any], AfterValidator(_check_custom_keys)]


class _Update(_Validated):
    """Field yang tidak dikirim tidak diubah; `null` hanya sah untuk field di `nullable`."""

    nullable: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def _no_null_for_required(self) -> Self:
        for name in self.model_fields_set - self.nullable:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class CompanyCreate(_Validated):
    code: str = Field(min_length=1, max_length=32)
    legal_name: str = Field(min_length=1, max_length=200)
    npwp: str | None = None
    address: str = ""
    logo_key: str | None = Field(default=None, max_length=512)
    functional_currency: str = "IDR"
    timezone: str = "Asia/Jakarta"
    default_language: Literal["id", "en"] = "id"
    fiscal_year_start_month: int = Field(default=1, ge=1, le=12)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class LogoUploadRequest(_Strict):
    content_type: Literal["image/png", "image/jpeg", "image/webp"]
    size: int = Field(ge=1, le=LOGO_MAX_BYTES)


class LogoUploadResponse(BaseModel):
    logo_key: str
    upload: UploadTarget


class LogoDownloadResponse(BaseModel):
    url: str
    expires_at: datetime


class CompanyUpdate(_Update):
    code: str | None = Field(default=None, min_length=1, max_length=32)
    legal_name: str | None = Field(default=None, min_length=1, max_length=200)
    npwp: str | None = None
    address: str | None = None
    logo_key: str | None = Field(default=None, max_length=512)
    functional_currency: str | None = None
    timezone: str | None = None
    default_language: Literal["id", "en"] | None = None
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)
    custom_fields: CustomFieldsIn | None = None

    nullable = frozenset({"npwp", "logo_key"})


class BranchCreate(_Validated):
    company_id: UUID
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    address: str = ""
    timezone: str | None = None
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class BranchUpdate(_Update):
    nullable = frozenset({"timezone"})

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    address: str | None = None
    timezone: str | None = None
    custom_fields: CustomFieldsIn | None = None


class WarehouseCreate(_Validated):
    company_id: UUID
    branch_id: UUID | None = None
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class WarehouseUpdate(_Update):
    nullable = frozenset({"branch_id"})

    branch_id: UUID | None = None
    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    custom_fields: CustomFieldsIn | None = None


_SETTINGS_MAX_KEYS = 50
_SETTINGS_MAX_BYTES = 16 * 1024
_SETTINGS_MAX_DEPTH = 5


def _check_text(value: str) -> None:
    """Tolak NUL dan surrogate tak berpasangan (ditolak PostgreSQL → 500 bila lolos)."""
    if "\x00" in value:
        raise ValueError("NUL character is not allowed")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("invalid unicode text") from None


def _walk_settings(value: Any, depth: int) -> None:
    if depth > _SETTINGS_MAX_DEPTH:
        raise ValueError(f"settings nested deeper than {_SETTINGS_MAX_DEPTH} levels")
    if isinstance(value, str):
        _check_text(value)
    elif isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError("settings keys must be strings")
            _check_text(k)
            _walk_settings(v, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _walk_settings(v, depth + 1)


def validate_settings(value: dict[str, Any]) -> dict[str, Any]:
    """Batas pengaturan company; dipakai untuk patch DAN hasil gabungan (service).

    Kedalaman <= 5 level (dict teratas = 1), <= 50 kunci level atas, <= 16KB JSON, tanpa
    NaN/Infinity, NUL, atau surrogate tak berpasangan.
    """
    if len(value) > _SETTINGS_MAX_KEYS:
        raise ValueError(f"settings has more than {_SETTINGS_MAX_KEYS} keys")
    if any(not 1 <= len(k) <= 64 for k in value):
        raise ValueError("settings keys must be 1-64 characters")
    _walk_settings(value, 1)
    try:
        size = len(json.dumps(value, allow_nan=False).encode())
    except ValueError:
        raise ValueError("settings must be finite JSON (no NaN/Infinity)") from None
    if size > _SETTINGS_MAX_BYTES:
        raise ValueError("settings is too large")
    return value


class CompanySettingsPatch(_Strict):
    """Patch pengaturan company (CORE-ORG-05): merge dangkal; kunci level atas menimpa.

    PERINGATAN: settings dibaca semua pemegang `org.company.view` dan tidak dienkripsi; JANGAN
    menyimpan rahasia/kredensial (API key, password, token) di sini.
    """

    settings: dict[str, Any]

    @field_validator("settings")
    @classmethod
    def _bounded(cls, v: dict[str, Any]) -> dict[str, Any]:
        return validate_settings(v)


class _Read(BaseModel):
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


class CompanyRead(_Read):
    code: str
    legal_name: str
    npwp: str | None
    address: str
    logo_key: str | None
    functional_currency: str
    timezone: str
    default_language: str
    fiscal_year_start_month: int
    settings: dict[str, Any]


class BranchRead(_Read):
    company_id: UUID
    code: str
    name: str
    address: str
    timezone: str | None


class WarehouseRead(_Read):
    company_id: UUID
    branch_id: UUID | None
    # Nama cabang saja (ADR 0019 §3): bagian dari gudang yang boleh dilihat, juga tanpa izin/scope
    # melihat cabangnya. `None` = tanpa cabang.
    branch_id_label: str | None = None
    code: str
    name: str


class _PageOut(BaseModel):
    """Halaman hasil list (grammar standar, ADR 0019 §3); perluasan aditif dari `has_more`.

    `total` = hitungan terbatas (maks. 100000); `total_exact=False` bila lebih banyak.
    """

    page: int
    page_size: int
    has_more: bool
    total: int
    total_exact: bool
    groups: list[ListGroup] | None = None
    groups_truncated: bool = False


class CompanyPage(_PageOut):
    items: list[CompanyRead]


class BranchPage(_PageOut):
    items: list[BranchRead]


class WarehousePage(_PageOut):
    items: list[WarehouseRead]
