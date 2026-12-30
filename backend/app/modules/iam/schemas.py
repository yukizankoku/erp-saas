"""Schema API role & permission (#65, ADR 0008 §9)."""

import unicodedata
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)

from app.core.iam.registry import registry
from app.modules.auth.schemas import clean_full_name
from app.modules.iam.models import MAX_ROLE_PERMISSIONS

MAX_DESCRIPTION = 500


MAX_NAME = 100
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"})
# Tampak kosong tetapi berkategori huruf/tanda/simbol (Hangul filler, CGJ, braille kosong, dll.).
_BLANK = frozenset(
    "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0\U00016fe4\U0001d159"
)


def _hidden(char: str) -> bool:
    return (
        unicodedata.category(char) in _HIDDEN_CATEGORIES
        or char in _BLANK
        or 0xFE00 <= ord(char) <= 0xFE0F  # variation selector
        or 0xE0100 <= ord(char) <= 0xE01EF
    )


def _role_name(value: str) -> str:
    """Nama role satu baris tanpa karakter tersembunyi, dinormalkan NFKC: dua role yang tampak sama
    harus bentrok, agar role tiruan tidak ditugaskan karena keliru."""
    name = " ".join(unicodedata.normalize("NFKC", value).split())  # spasi ganda tampak tunggal
    if any(_hidden(c) for c in (*value, *name)):
        raise ValueError("must not contain control or invisible characters")
    if not 1 <= len(name) <= MAX_NAME:
        raise ValueError(f"must be 1 to {MAX_NAME} characters")
    return name


def _no_control(value: str) -> str:
    if any(unicodedata.category(c) in ("Cc", "Cf") and c != "\n" for c in value):
        raise ValueError("must not contain control characters")
    return value


def _registered(value: str) -> str:
    if not registry.is_registered(value):
        raise ValueError("unknown permission code")
    return value


def _drop_stale(value: list[str]) -> list[str]:
    """Kode usang tidak memberi hak dan akan ditolak bila dikirim balik lewat PATCH."""
    return [code for code in value if registry.is_registered(code)]


RegisteredCodes = Annotated[list[str], AfterValidator(_drop_stale)]
RoleName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NAME),
    AfterValidator(_role_name),
]
Description = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=MAX_DESCRIPTION),
    AfterValidator(_no_control),
]
Permissions = Annotated[
    list[Annotated[str, StringConstraints(max_length=100), AfterValidator(_registered)]],
    Field(max_length=MAX_ROLE_PERMISSIONS),
]


class RoleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: RoleName
    description: Description = ""
    permissions: Permissions = []


class RoleUpdate(BaseModel):
    """PATCH: field yang tidak dikirim tidak berubah; `permissions` mengganti seluruh daftar."""

    model_config = ConfigDict(extra="forbid")

    name: RoleName | None = None
    description: Description | None = None
    permissions: Permissions | None = None

    @model_validator(mode="after")
    def _no_explicit_null(self) -> Self:
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("fields must not be null")
        return self


class RoleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str
    template_key: str | None
    # Owner: semua permission, termasuk modul baru; `permissions` kosong dan tak dapat diubah.
    grants_all: bool
    permissions: RegisteredCodes
    updated_at: datetime
    version: int


class RolePage(BaseModel):
    items: list[RoleRead]
    page: int
    page_size: int
    has_more: bool


class PermissionMenu(BaseModel):
    module: str
    menu: str
    label_key: str
    actions: list[str]


MAX_MEMBER_ROLES = 50
# Baris ditulis satu per satu di bawah kunci tenant; lebih dari ini pakai company penuh.
MAX_MEMBER_SCOPES = 100


class MemberRoleRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    template_key: str | None
    grants_all: bool


class MemberRoleRead(MemberRoleRef):
    """Detail member memuat isi role, agar admin melihat izin yang sebenarnya diberikan."""

    permissions: RegisteredCodes


class MemberScope(BaseModel):
    """Seluruh company (hanya `company_id`), satu cabang, atau satu gudang."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    company_id: UUID
    branch_id: UUID | None = None
    warehouse_id: UUID | None = None

    @model_validator(mode="after")
    def _one_unit(self) -> Self:
        if self.branch_id is not None and self.warehouse_id is not None:
            raise ValueError("choose either branch_id or warehouse_id")
        return self


class MemberListItem(BaseModel):
    id: UUID
    user_id: UUID
    full_name: str
    email: str
    status: str
    # True = semua data tenant, tanpa baris scope.
    scope_all: bool
    roles: list[MemberRoleRef]
    version: int


class MemberRead(BaseModel):
    id: UUID
    user_id: UUID
    full_name: str
    email: str
    status: str
    scope_all: bool
    scopes: list[MemberScope]
    roles: list[MemberRoleRead]
    photo_updated_at: datetime | None  # None = belum ada foto (`…/photo`)
    created_at: datetime
    updated_at: datetime
    # Naik juga saat role atau scope member berubah (`If-Match`).
    version: int


class MemberPage(BaseModel):
    items: list[MemberListItem]
    page: int
    page_size: int
    has_more: bool


class MemberRolesUpdate(BaseModel):
    """Mengganti seluruh role member."""

    model_config = ConfigDict(extra="forbid")

    role_ids: list[UUID] = Field(max_length=MAX_MEMBER_ROLES)


class _ScopeChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_all: bool
    scopes: list[MemberScope] = Field(max_length=MAX_MEMBER_SCOPES)

    @model_validator(mode="after")
    def _all_without_rows(self) -> Self:
        if self.scope_all and self.scopes:
            raise ValueError("scopes must be empty when scope_all is true")
        return self


class MemberScopesUpdate(_ScopeChoice):
    """Mengganti seluruh scope member; kosong tanpa `scope_all` = tidak melihat data apa pun."""


# ------------------------------------------------------------------------------ undangan (#65)
InviteEmail = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        min_length=3,
        max_length=254,
        # Satu alamat ASCII polos: tanpa nama tampilan, spasi, atau daftar penerima.
        pattern=r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$",
    ),
]


class InvitationCreate(_ScopeChoice):
    email: InviteEmail
    role_ids: list[UUID] = Field(max_length=MAX_MEMBER_ROLES)
    # False = admin menyampaikan sendiri lewat tautan (`POST /invitations/{id}/link`).
    send_email: bool = True


class InvitationRead(BaseModel):
    id: UUID
    email: str
    scope_all: bool
    scopes: list[MemberScope]
    roles: list[MemberRoleRef]
    invited_by_name: str | None
    created_at: datetime
    # Akhir masa berlaku email/tautan terakhir; null = belum dikirim dan belum ada tautan.
    expires_at: datetime | None


class InvitationPage(BaseModel):
    items: list[InvitationRead]
    page: int
    page_size: int
    has_more: bool


class InvitationLink(BaseModel):
    url: str
    expires_at: datetime


class InvitationToken(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: SecretStr


def _visible(name: str) -> str:
    if not any(char.isalnum() and not _hidden(char) for char in name):
        raise ValueError("name needs at least one letter or digit")
    return name


# Nama orang atau perusahaan: satu baris yang terbaca, tanpa karakter kontrol/format.
OneLineName = Annotated[
    str,
    BeforeValidator(clean_full_name),
    StringConstraints(min_length=1, max_length=200),
    AfterValidator(_visible),
]


class InvitationRegister(InvitationToken):
    full_name: OneLineName
    password: SecretStr


class InvitationOfferRead(BaseModel):
    """`has_account`: true = masuk dulu lalu `accept`; false = `register`. null pada tautan yang
    disalin admin: tawarkan keduanya (#384)."""

    model_config = ConfigDict(from_attributes=True)

    tenant_name: str
    invited_by_name: str
    email: str
    expires_at: datetime
    has_account: bool | None


class InvitationAccepted(BaseModel):
    tenant_id: UUID


# ----------------------------------------------------------------- pendaftaran mandiri (#26)
class SignupStatus(BaseModel):
    open: bool


class SignupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: InviteEmail


class SignupToken(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: SecretStr


class SignupOffer(BaseModel):
    """`existing_account`: email ini sudah punya akun yang belum terbukti miliknya; melanjutkan
    mengganti kata sandinya dan mengeluarkan semua perangkat."""

    model_config = ConfigDict(from_attributes=True)

    email: str
    expires_at: datetime
    existing_account: bool


class SignupComplete(SignupToken):
    full_name: OneLineName
    password: SecretStr
    company_name: OneLineName
    industry: Literal["trading", "retail_fnb", "services", "manufacturing"] | None = None


class SignupCompleted(BaseModel):
    tenant_id: UUID
