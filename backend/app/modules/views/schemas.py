"""Schema Pydantic API saved view. Ketat: definisi disimpan apa adanya, jadi dibatasi di sini."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.framework.resource_schemas import check_text

NAME_MAX = 60
MAX_DEFINITION_BYTES = 16 * 1024


def _clean(value: str) -> str:
    check_text(value)
    return value


def _text(max_length: int, min_length: int = 0) -> object:
    return StringConstraints(min_length=min_length, max_length=max_length)


Key = Annotated[str, _text(100, 1), AfterValidator(_clean)]
# Nilai filter `in` memuat s.d. 50 nilai (UUID), sama dengan batas filter list.
FilterValue = Annotated[str, _text(2000), AfterValidator(_clean)]
ViewName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX),
    AfterValidator(_clean),
]


class SortDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: Key
    dir: Literal["asc", "desc"]


class ViewDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search: Annotated[str, _text(200), AfterValidator(_clean)] = ""
    filters: dict[Key, FilterValue] = Field(default_factory=dict, max_length=50)
    sort: SortDef | None = None
    columns: list[Key] = Field(default_factory=list, max_length=100)
    groupBy: Key | None = None  # bentuk `SavedView` di web

    @model_validator(mode="after")
    def _size(self) -> Self:
        if len(self.model_dump_json().encode()) > MAX_DEFINITION_BYTES:
            raise ValueError(f"definition exceeds {MAX_DEFINITION_BYTES} bytes")
        return self


class ViewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=64)
    name: ViewName
    definition: ViewDefinition
    is_default: bool = False


class ViewUpdate(BaseModel):
    """Field yang tak dikirim tidak diubah; `null` ditolak."""

    model_config = ConfigDict(extra="forbid")

    name: ViewName | None = None
    definition: ViewDefinition | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not self.model_fields_set or any(
            getattr(self, f) is None for f in self.model_fields_set
        ):
            raise ValueError("send name and/or definition, without null")
        return self


class ViewRead(BaseModel):
    id: UUID
    model: str
    name: str
    definition: ViewDefinition
    is_default: bool
    version: int


class ViewList(BaseModel):
    items: list[ViewRead]
