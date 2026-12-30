"""Port definisi custom field untuk metadata UI (ADR 0019 §2 / ADR 0014).

Implementasi nyata (`app/modules/meta/custom_fields.py`, #192) menyediakan definisi efektif untuk
company aktif (tenant + company, override company) yang terlihat bagi role pemanggil. Penyuntikan
lewat dependency `get_custom_field_source` (di-override test).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from app.framework.custom_fields.visibility import FieldAudience


@dataclass(frozen=True, slots=True)
class CustomOption:
    value: str
    label_id: str  # teks, bukan kunci i18n
    label_en: str


@dataclass(frozen=True, slots=True)
class CustomFieldDef:
    key: str  # tanpa prefix `cf.`
    label_id: str  # teks, bukan kunci i18n
    label_en: str
    type: str = "text"  # salah satu `FIELD_TYPES` metadata
    required: bool = False
    read_only: bool = False
    filterable: bool = False
    options: tuple[CustomOption, ...] = ()
    multiple: bool = False  # multi_choice
    ref_model: str | None = None  # relation → `ref.model`
    # Operator filter field kustom (ADR 0014 §6: eq/in, contains untuk multi_choice); kosong =
    # bawaan tipe metadata.
    filter_ops: tuple[str, ...] = ()
    max_length: int | None = None  # text
    scale: int | None = None  # digit di belakang koma; 0 = bilangan bulat
    currency: str | None = None  # money dengan mata uang tetap
    default: Any = None  # bentuk JSON kanonik; mengisi form record baru
    personal: bool = False  # data pribadi: web tidak menyimpannya di draf form


@dataclass(frozen=True, slots=True)
class CustomFieldSet:
    fields: Sequence[CustomFieldDef] = ()
    # Penanda perubahan untuk ETag: digest isi field yang terlihat pemanggil.
    marker: str = ""


class CustomFieldSource(Protocol):
    async def definitions(
        self, model_key: str, *, company_id: UUID | None, audience: FieldAudience
    ) -> CustomFieldSet: ...


class NoCustomFields:
    async def definitions(
        self, model_key: str, *, company_id: UUID | None, audience: FieldAudience
    ) -> CustomFieldSet:
        return CustomFieldSet()
