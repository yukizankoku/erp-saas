"""Skema respons metadata model (bentuk = `ModelMeta` di `web/src/records/meta.ts` + tambahan)."""

from typing import Any

from pydantic import BaseModel, Field


class ModelMetaRead(BaseModel):
    meta_version: int
    key: str
    labelKey: str
    pluralLabelKey: str
    idKey: str
    titleField: str
    fields: list[dict[str, Any]]
    actions: dict[str, bool]
    endpoints: dict[str, str]
    workflow: dict[str, Any] | None = None
    panels: list[dict[str, Any]] = Field(default_factory=list)
