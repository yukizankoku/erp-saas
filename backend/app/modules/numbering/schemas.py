"""Schema Pydantic seri penomoran; validasi pola dipakai ulang dari `pattern.py`."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.numbering.errors import InvalidPattern
from app.modules.numbering.pattern import parse_pattern, validate_doc_type

ResetPeriod = Literal["never", "yearly", "monthly"]
NO_NUL = r"^[^\x00]*$"  # PostgreSQL menolak NUL di teks (kalau lolos → 500)


class SeriesCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=False)

    company_id: UUID
    branch_id: UUID | None = None
    doc_type: str = Field(min_length=1, max_length=64)
    pattern: str = Field(min_length=1, max_length=100)
    reset_period: ResetPeriod = "never"
    gapless: bool = True
    device_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=NO_NUL)
    active: bool = True

    @model_validator(mode="after")
    def _validate(self) -> Self:
        try:
            validate_doc_type(self.doc_type)
            parse_pattern(self.pattern, self.reset_period)
        except InvalidPattern as exc:
            raise ValueError(exc.reason) from exc
        return self


class SeriesUpdate(BaseModel):
    """Field yang tak dikirim tidak diubah. company/cabang/doc_type/device tak bisa diubah."""

    pattern: str | None = Field(default=None, min_length=1, max_length=100)
    reset_period: ResetPeriod | None = None
    gapless: bool | None = None
    active: bool | None = None

    @model_validator(mode="after")
    def _no_null(self) -> Self:
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class SeriesRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    company_id: UUID
    branch_id: UUID | None
    doc_type: str
    pattern: str
    reset_period: ResetPeriod
    gapless: bool
    device_id: str | None
    active: bool
    version: int


class SeriesPage(BaseModel):
    items: list[SeriesRead]
    page: int
    page_size: int
    has_more: bool


class PreviewRequest(BaseModel):
    company_id: UUID
    branch_id: UUID | None = None
    pattern: str = Field(min_length=1, max_length=100)
    reset_period: ResetPeriod = "never"


class PreviewRead(BaseModel):
    sample: str
