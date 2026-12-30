"""Schema Pydantic API approval (ADR 0018, addendum B1). Respons tidak membocorkan id membership
/role approver dari snapshot (hanya nomor jenjang, nama, tipe approver)."""

from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ApproverType = Literal["user", "role", "position", "supervisor"]
NO_NUL = r"^[^\x00]*$"  # PostgreSQL menolak NUL di teks/JSONB (kalau lolos → 500, #190)
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=NO_NUL)
]
Text = Annotated[str, StringConstraints(max_length=2000, pattern=NO_NUL)]


class FlowCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_type: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=NO_NUL)]
    name: Name
    company_id: UUID | None = None  # None = berlaku seluruh tenant


class RouteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    priority: Annotated[int, Field(ge=0, le=10_000)]
    condition: dict[str, Any] | None = None  # None = route default (tepat satu per versi)


class LevelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level_no: Annotated[int, Field(ge=1, le=50)]
    name: Name
    approver_type: ApproverType
    membership_id: UUID | None = None
    role_id: UUID | None = None
    ref: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=NO_NUL)] | None = (
        None
    )


class _Update(BaseModel):
    """Hanya field yang dikirim yang berubah; `null` hanya sah untuk field di `nullable`."""

    model_config = ConfigDict(extra="forbid")

    nullable: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def _no_null(self) -> Self:
        if any(getattr(self, name) is None for name in self.model_fields_set - self.nullable):
            raise ValueError("fields must not be null")
        return self


class RouteUpdate(_Update):
    """`condition: null` menjadikannya route default."""

    name: Name | None = None
    priority: Annotated[int, Field(ge=0, le=10_000)] | None = None
    condition: dict[str, Any] | None = None

    nullable = frozenset({"condition"})


class LevelUpdate(_Update):
    """Approver diganti utuh: `approver_type` beserta sumbernya (`membership_id`, `role_id`, atau
    `ref`)."""

    level_no: Annotated[int, Field(ge=1, le=50)] | None = None
    name: Name | None = None
    approver_type: ApproverType | None = None
    membership_id: UUID | None = None
    role_id: UUID | None = None
    ref: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=NO_NUL)] | None = (
        None
    )

    nullable = frozenset({"membership_id", "role_id", "ref"})

    @model_validator(mode="after")
    def _whole_approver(self) -> Self:
        if self.model_fields_set & self.nullable and self.approver_type is None:
            raise ValueError("approver_type is required to change the approver")
        return self


class LevelRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    version: int
    level_no: int
    name: str
    approver_type: str
    approver_membership_id: UUID | None
    approver_role_id: UUID | None
    approver_ref: str | None


class RouteRead(BaseModel):
    id: UUID
    version: int
    name: str
    priority: int
    condition: dict[str, Any] | None
    condition_hidden: bool = False  # syaratnya ada, tetapi memakai field yang tertutup bagi pembaca
    levels: list[LevelRead]


class VersionRead(BaseModel):
    id: UUID
    flow_id: UUID
    version_no: int
    status: str
    published_at: datetime | None
    routes: list[RouteRead]


class FlowRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_type: str
    company_id: UUID | None
    name: str
    is_active: bool
    created_at: datetime


class FlowDetail(FlowRead):
    versions: list[VersionRead]


class FlowPage(BaseModel):
    items: list[FlowRead]
    page: int
    page_size: int
    has_more: bool


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_level: Annotated[int, Field(ge=1)]  # jenjang yang dilihat klien (anti-usang)
    comment: Text | None = None


class DecisionBody(BaseModel):
    """Reject/return: alasan wajib (min. 3 karakter bersih; divalidasi service -> 422)."""

    model_config = ConfigDict(extra="forbid")

    expected_level: Annotated[int, Field(ge=1)]
    reason: Text


class CommentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Text


class CancelBody(BaseModel):
    """Alasan opsional bagi pengaju, wajib (min. 3 karakter bersih) bagi pengelola alur."""

    model_config = ConfigDict(extra="forbid")

    reason: Text | None = None


class LevelView(BaseModel):
    level_no: int
    name: str
    approver_type: str


class RequestRead(BaseModel):
    id: UUID
    document_type: str
    document_id: UUID
    company_id: UUID | None
    status: str
    current_level: int
    level_count: int
    submitted_by: UUID
    submitted_at: datetime
    decided_at: datetime | None
    context_snapshot: dict[str, Any]
    levels: list[LevelView]


class ActionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    request_id: UUID
    level_no: int | None
    action: str
    actor_user_id: UUID
    comment: str | None
    created_at: datetime
    actor_name: str | None = None


class RequestDetail(RequestRead):
    document_label: str | None = None
    link: str | None = None
    # Lampiran yang dihapus sejak persetujuan terakhir (atau pengajuan pertama bila belum ada).
    files_deleted: int = 0
    actions: list[ActionRead]
    submitted_by_name: str | None = None
    # Petunjuk UI: aksi yang tersedia bagi pemanggil (server mengecek ulang saat aksi).
    can_decide: bool = False
    can_comment: bool = False
    cancel_as: Literal["submitter", "manager"] | None = None


class InboxItem(RequestRead):
    document_label: str | None
    link: str | None
    submitted_by_name: str | None = None


class InboxPage(BaseModel):
    items: list[InboxItem]
    page: int
    page_size: int
    has_more: bool
    # Batas pemeriksaan tercapai: mungkin masih ada yang menunggu aksi user tetapi belum tampil.
    truncated: bool = False
    # Pemanggil boleh membuka `GET /requests` (semua yang menunggu) dan membatalkannya.
    can_manage: bool = False


class PendingItem(InboxItem):
    # False = tak ada lagi yang sah memutuskan jenjang berjalan; hanya bisa dibatalkan.
    has_approver: bool


class PendingPage(BaseModel):
    items: list[PendingItem]
    page: int
    page_size: int
    has_more: bool


class ActionResult(BaseModel):
    """Hasil aksi; `request_status`/`document_status` pasca-aksi, `replayed` bila kunci diulang."""

    request_id: UUID | None
    request_status: str | None
    current_level: int | None
    document_status: str
    replayed: bool


class DocumentTypeList(BaseModel):
    """Jenis dokumen yang bisa diajukan untuk disetujui; nama tampil = `model.<kunci>`."""

    items: list[str]


class HistoryRead(BaseModel):
    document_type: str
    document_id: UUID
    actions: list[ActionRead]
