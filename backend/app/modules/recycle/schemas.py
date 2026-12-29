"""Skema API Recycle Bin (ADR 0013 addendum)."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class DeletedItem(BaseModel):
    model: str  # nama tabel terdaftar di registry recycle (allowlist)
    id: UUID
    label: str | None  # ringkasan aman (kolom `__recycle_search__` pertama), bukan seluruh record
    deleted_at: datetime
    deleted_by: UUID | None
    company_id: UUID | None
    purge_at: datetime | None  # None = dikecualikan dari purge


class DeletedPage(BaseModel):
    items: list[DeletedItem]
    page: int
    page_size: int
    has_more: bool
    models: list[str]  # jenis yang boleh dilihat pemanggil, untuk pilihan filter


class RestoredRef(BaseModel):
    model: str
    id: UUID


class RestoreResult(BaseModel):
    model: str
    id: UUID
    restored: list[RestoredRef]  # termasuk anak sebatch
