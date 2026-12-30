"""Schema Pydantic modul org (dipakai controller di bagian B) + validator murni."""

import json
import re
from datetime import datetime
from functools import lru_cache
from typing import Any, Literal
from uuid import UUID
from zoneinfo import available_timezones

from pydantic import (
    BaseModel,
    Field,
    field_validator,
)

from app.framework.attachments.schemas import UploadTarget
from app.framework.resource_schemas import (
    CleanInput,
    CustomFieldsIn,
    ListPage,
    PatchInput,
    RecordRead,
    StrictInput,
    check_text,
)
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


class _Validated(CleanInput):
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


class _Update(_Validated, PatchInput):
    """Patch dengan validator org di atas."""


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


class LogoUploadRequest(StrictInput):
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


def _walk_settings(value: Any, depth: int) -> None:
    if depth > _SETTINGS_MAX_DEPTH:
        raise ValueError(f"settings nested deeper than {_SETTINGS_MAX_DEPTH} levels")
    if isinstance(value, str):
        check_text(value)
    elif isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError("settings keys must be strings")
            check_text(k)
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


class CompanySettingsPatch(StrictInput):
    """Patch pengaturan company (CORE-ORG-05): merge dangkal; kunci level atas menimpa.

    PERINGATAN: settings dibaca semua pemegang `org.company.view` dan tidak dienkripsi; JANGAN
    menyimpan rahasia/kredensial (API key, password, token) di sini.
    """

    settings: dict[str, Any]

    @field_validator("settings")
    @classmethod
    def _bounded(cls, v: dict[str, Any]) -> dict[str, Any]:
        return validate_settings(v)


class CompanyRead(RecordRead):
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


class BranchRead(RecordRead):
    company_id: UUID
    code: str
    name: str
    address: str
    timezone: str | None


class WarehouseRead(RecordRead):
    company_id: UUID
    branch_id: UUID | None
    # Nama cabang saja (ADR 0019 §3): bagian dari gudang yang boleh dilihat, juga tanpa izin/scope
    # melihat cabangnya. `None` = tanpa cabang.
    branch_id_label: str | None = None
    code: str
    name: str


class CompanyPage(ListPage):
    items: list[CompanyRead]


class CompanyChoice(BaseModel):
    """Isi pemilih perusahaan. Terlihat semua anggota tanpa `org.company.view` (ADR 0008 §13):
    jangan menambah field di sini tanpa keputusan PO."""

    id: UUID
    code: str
    legal_name: str


class CompanyChoicePage(ListPage):
    items: list[CompanyChoice]


class BranchPage(ListPage):
    items: list[BranchRead]


class WarehousePage(ListPage):
    items: list[WarehouseRead]
