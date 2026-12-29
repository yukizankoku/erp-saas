"""Schema API lampiran. Kolom sistem (tenant_id, storage_key, sha256, ...) tak pernah dari klien."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_model: str = Field(min_length=1, max_length=64)
    parent_id: UUID
    filename: str = Field(min_length=1, max_length=1024)
    size_bytes: int = Field(gt=0)


class UploadTarget(BaseModel):
    url: str
    method: str
    headers: dict[str, str]
    expires_at: datetime


class AttachmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    parent_model: str
    parent_id: UUID
    filename: str
    size_bytes: int
    content_type: str | None
    sha256: str | None
    status: str
    uploaded_by: UUID
    uploaded_by_name: str | None = None
    added_after_approval: bool = False  # diisi pada daftar dan konfirmasi
    created_at: datetime


class UploadResponse(BaseModel):
    attachment: AttachmentOut
    upload: UploadTarget


class DownloadResponse(BaseModel):
    url: str
    expires_at: datetime
    filename: str
