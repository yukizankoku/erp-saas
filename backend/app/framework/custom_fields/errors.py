"""Error dynamic fields (Problem Details; pesan id+en di `app.framework.errors._MESSAGES`)."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.framework.errors import RecordError

# Kode per-item pada `custom_field.invalid` (ADR 0014 §5).
ITEM_CODES = frozenset(
    {
        "required",
        "type",
        "min_length",
        "max_length",
        "min",
        "max",
        "scale",
        "choice",
        "currency",
        "reference_invalid",
        "unknown",
        "too_large",
    }
)


@dataclass(frozen=True, slots=True)
class FieldIssue:
    """Satu temuan validasi: `key` None = level dokumen (`custom_fields` secara keseluruhan)."""

    key: str | None
    code: str

    def __post_init__(self) -> None:
        if self.code not in ITEM_CODES:
            raise ValueError(f"unknown custom field issue code {self.code!r}")


class CustomFieldsInvalid(RecordError):
    """422 `custom_field.invalid` dengan `errors: [{loc, code, msg}]` per field."""

    code = "custom_field.invalid"
    status_code = 422
    item_message_prefix = "custom_field.item."

    def __init__(self, issues: Iterable[FieldIssue]) -> None:
        self.issues = tuple(issues)
        super().__init__(self.code)
        self.errors: tuple[dict[str, Any], ...] = tuple(
            {
                "loc": ["custom_fields"] if i.key is None else ["custom_fields", i.key],
                "code": i.code,
            }
            for i in self.issues
        )


class ModelInvalid(RecordError):
    """Key model tak terdaftar sebagai customizable (deny-by-default)."""

    code = "custom_field.model_invalid"
    status_code = 422


class DefinitionInvalid(RecordError):
    """Definisi tak valid / mengubah properti immutable. `reason` hanya untuk log/test."""

    code = "custom_field.definition_invalid"
    status_code = 422

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TypeMismatch(RecordError):
    code = "custom_field.type_mismatch"
    status_code = 409


class KeyReserved(RecordError):
    code = "custom_field.key_reserved"
    status_code = 409


class LimitExceeded(RecordError):
    code = "custom_field.limit_exceeded"
    status_code = 422


class FieldRestricted(RecordError):
    """Definisi dibatasi untuk role lain; hanya Owner atau pemegang role itu yang mengaturnya."""

    code = "custom_field.restricted"
    status_code = 403


class NotFilterable(RecordError):
    """Key tak dikenal / tak terlihat / tak filterable / operator tak didukung (identik)."""

    code = "custom_field.not_filterable"
    status_code = 422
