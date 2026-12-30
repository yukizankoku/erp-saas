"""Schema respons definisi field kustom. Input memakai `DefinitionCreate`/`DefinitionUpdate`."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class FieldModelRead(BaseModel):
    """Jenis data yang bisa diberi field kustom; nama tampil = `model.<key>`."""

    key: str
    has_company: bool  # False = hanya definisi untuk semua perusahaan


class FieldModelList(BaseModel):
    """`can_create*`: petunjuk UI menurut izin dan scope pemanggil; penegakan tetap di service."""

    items: list[FieldModelRead]
    can_create_shared: bool  # field untuk semua perusahaan
    can_create_company: bool  # field untuk perusahaan aktif (X-Company-Id)


class DefinitionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    model_key: str
    field_key: str
    field_type: str
    company_id: UUID | None
    label: dict[str, str]
    help_text: dict[str, str]
    required: bool
    default_value: Any
    config: dict[str, Any]
    filterable: bool
    personal: bool
    tab: str | None
    section: str | None
    sort_order: int
    visible_role_ids: list[UUID] | None
    editable_role_ids: list[UUID] | None
    active: bool
    version: int
    can_manage: bool = False  # petunjuk UI; penegakan tetap di service


class DefinitionPage(BaseModel):
    items: list[DefinitionRead]
    page: int
    page_size: int
    has_more: bool


class DefinitionUsage(BaseModel):
    """Data aktif yang terisi field ini, dalam scope pemanggil. `capped` = sebenarnya lebih.
    `flows` = nama alur persetujuan terbit yang memakainya di syarat."""

    count: int
    capped: bool
    flows: list[str]
