"""Port definisi custom field (ADR 0019 §2 / ADR 0014); default kosong sampai ADR 0014 hadir.

Implementasi nyata menyediakan definisi efektif untuk company aktif (tenant + company, override
company) yang terlihat bagi role pemanggil. Penyuntikan lewat dependency `get_custom_field_source`
(di-override test / dirakit modul customization).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class CustomFieldDef:
    key: str  # tanpa prefix `cf.`
    label_id: str  # teks, bukan kunci i18n
    label_en: str
    type: str = "text"  # salah satu `FIELD_TYPES`
    required: bool = False
    read_only: bool = False
    filterable: bool = False
    options: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CustomFieldSet:
    fields: Sequence[CustomFieldDef] = ()
    # Penanda perubahan untuk ETag: mis. f"{max(updated_at).isoformat()}:{jumlah}".
    marker: str = ""


class CustomFieldSource(Protocol):
    async def definitions(
        self,
        model_key: str,
        *,
        company_id: UUID | None,
        permissions: frozenset[str],
        user_id: UUID,
    ) -> CustomFieldSet: ...


class NoCustomFields:
    async def definitions(
        self,
        model_key: str,
        *,
        company_id: UUID | None,
        permissions: frozenset[str],
        user_id: UUID,
    ) -> CustomFieldSet:
        return CustomFieldSet()
