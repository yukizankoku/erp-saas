"""`CustomFieldService`: definisi field kustom + validasi/serialisasi nilai (CORE-DYN-01..05).

Service tidak commit (transaksi milik pemanggil). Definisi dimuat sekali per (model, company) per
sesi (`session.info`) dan dibuang setiap kali definisi berubah di sesi yang sama. Semua query lewat
`TenantRepository.select()` (tenant + belum dihapus); pengecualian: pencarian key terhapus
(dicadangkan) memakai `select` dengan filter tenant eksplisit.
"""

import json
from collections.abc import Collection, Mapping, Sequence
from typing import Annotated, Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import get_context, require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.attachments.models import STATUS_READY, Attachment
from app.framework.custom_fields.errors import (
    CustomFieldsInvalid,
    DefinitionInvalid,
    FieldIssue,
    FieldRestricted,
    KeyReserved,
    LimitExceeded,
    NotFilterable,
    TypeMismatch,
)
from app.framework.custom_fields.field_types import (
    FIELD_KEY_RE,
    FIELD_TYPES,
    FieldSpec,
    ValueIssue,
    is_empty,
    is_storable,
    normalize_value,
    parse_uuid,
    validate_config,
    validate_default,
    validate_label,
)
from app.framework.custom_fields.filters import custom_filter_criteria
from app.framework.custom_fields.models import CustomFieldDefinition
from app.framework.custom_fields.registry import customizable
from app.framework.custom_fields.validated import ValidatedCustomFields
from app.framework.custom_fields.visibility import (
    NO_ROLES,
    FieldAudience,
    is_editable,
    is_visible,
)
from app.framework.errors import (
    CodeConflict,
    CompanyAccessDenied,
    PermissionDenied,
    RecordNotFound,
    ScopeDenied,
)
from app.framework.repository import UNIQUE_VIOLATION, Page, TenantRepository
from app.framework.scope import scope_columns

FIELDS_VIEW = "core.fields.view"
FIELDS_CONFIGURE = "core.fields.configure"

MAX_DEFINITIONS_PER_MODEL = 100
MAX_STORED_PER_MODEL = 200  # termasuk yang nonaktif
MAX_SERIALIZED_BYTES = 16 * 1024
MAX_INCOMING_KEYS = 100
MAX_ROLE_IDS = 50
MAX_HELP_LENGTH = 500
MAX_PLACEMENT_LENGTH = 64
MAX_USAGE_COUNT = 10_000
_CACHE_KEY = "custom_field_specs"


RoleIds = Annotated[list[UUID] | None, Field(max_length=MAX_ROLE_IDS)]


class DefinitionCreate(BaseModel):
    """Input definisi baru; validasi mendalam (config, default, override) ada di service."""

    model_config = ConfigDict(extra="forbid")

    model_key: str
    field_key: str
    field_type: str
    company_id: UUID | None = None
    label: dict[str, Any]
    help_text: dict[str, Any] = {}
    required: bool = False
    default_value: Any = None
    config: dict[str, Any] = {}
    filterable: bool = False
    personal: bool = False
    tab: str | None = None
    section: str | None = None
    sort_order: int = 0
    visible_role_ids: RoleIds = None
    editable_role_ids: RoleIds = None
    active: bool = True


class DefinitionUpdate(BaseModel):
    """Properti yang boleh diubah; `model_key`/`field_key`/`company_id`/`field_type` immutable."""

    model_config = ConfigDict(extra="forbid")

    label: dict[str, Any] | None = None
    help_text: dict[str, Any] | None = None
    required: bool | None = None
    default_value: Any = None
    config: dict[str, Any] | None = None
    filterable: bool | None = None
    personal: bool | None = None
    tab: str | None = None
    section: str | None = None
    sort_order: int | None = None
    visible_role_ids: RoleIds = None
    editable_role_ids: RoleIds = None
    active: bool | None = None


class DefinitionRepository(TenantRepository[CustomFieldDefinition]):
    model = CustomFieldDefinition

    def select(self) -> sa.Select[CustomFieldDefinition]:
        """Definisi tenant + definisi company dalam scope actor (di luar scope = tak ada)."""
        stmt = super().select()
        ctx = get_context()
        if ctx is not None and ctx.scope is not None and not ctx.scope.all:
            stmt = stmt.where(
                sa.or_(
                    CustomFieldDefinition.company_id.is_(None),
                    CustomFieldDefinition.company_id.in_(ctx.scope.visible_companies),
                )
            )
        return stmt

    async def company_overrides(
        self, model_key: str, field_keys: Collection[str]
    ) -> list[CustomFieldDefinition]:
        """Semua override company (aktif atau tidak) untuk key tertentu, tanpa filter scope."""
        await ensure_tenant_bound(self.session)
        stmt = sa.select(CustomFieldDefinition).where(
            CustomFieldDefinition.tenant_id == require_tenant_id(),
            CustomFieldDefinition.deleted_at.is_(None),
            CustomFieldDefinition.model_key == model_key,
            CustomFieldDefinition.field_key.in_(list(field_keys)),
            CustomFieldDefinition.company_id.is_not(None),
        )
        return list((await self.session.scalars(stmt)).all())

    async def for_model(
        self, model_key: str, company_ids: Collection[UUID] = ()
    ) -> list[CustomFieldDefinition]:
        """Definisi tenant + definisi company di `company_ids`; tenant lebih dulu."""
        await ensure_tenant_bound(self.session)
        scope: sa.ColumnElement[bool] = CustomFieldDefinition.company_id.is_(None)
        if company_ids:
            scope = sa.or_(scope, CustomFieldDefinition.company_id.in_(list(company_ids)))
        stmt = (
            self.select()
            .where(CustomFieldDefinition.model_key == model_key, scope)
            .order_by(CustomFieldDefinition.company_id.is_(None).desc(), CustomFieldDefinition.id)
            .execution_options(populate_existing=True)
        )
        return list((await self.session.scalars(stmt)).all())

    async def search(
        self,
        model_keys: Collection[str],
        *,
        only_company: UUID | None,
        active_company: UUID | None,
        active: bool | None,
        page: int,
        page_size: int,
    ) -> Page[CustomFieldDefinition]:
        """Definisi beberapa model, tenant lebih dulu. `active_company` (X-Company-Id) menyaring
        definisi company lain; `only_company` hanya definisi company itu."""
        await ensure_tenant_bound(self.session)
        table = CustomFieldDefinition
        stmt = self.select().where(table.model_key.in_(sorted(model_keys)))
        if active_company is not None:
            stmt = stmt.where(
                sa.or_(table.company_id.is_(None), table.company_id == active_company)
            )
        if only_company is not None:
            stmt = stmt.where(table.company_id == only_company)
        if active is not None:
            stmt = stmt.where(table.active.is_(active))
        stmt = stmt.order_by(
            table.model_key,
            table.company_id.asc().nulls_first(),
            table.sort_order,
            table.field_key,
            table.id,
        )
        limited = stmt.offset((page - 1) * page_size).limit(page_size + 1)
        rows = (await self.session.scalars(limited)).all()
        return Page(rows[:page_size], page, page_size, len(rows) > page_size)

    async def same_key(
        self, model_key: str, field_key: str, *, deleted: bool
    ) -> list[CustomFieldDefinition]:
        await ensure_tenant_bound(self.session)
        stmt = (
            sa.select(CustomFieldDefinition)
            .where(
                CustomFieldDefinition.tenant_id == require_tenant_id(),
                CustomFieldDefinition.model_key == model_key,
                CustomFieldDefinition.field_key == field_key,
                CustomFieldDefinition.deleted_at.is_not(None)
                if deleted
                else CustomFieldDefinition.deleted_at.is_(None),
            )
            .order_by(CustomFieldDefinition.deleted_at, CustomFieldDefinition.id)
        )
        return list(
            (await self.session.scalars(stmt.execution_options(populate_existing=True))).all()
        )

    async def history(self, model_key: str, keys: Collection[str]) -> list[CustomFieldDefinition]:
        """Semua definisi key ini, yang terhapus dulu (terlama ke terbaru), lalu yang masih ada."""
        table = CustomFieldDefinition
        await ensure_tenant_bound(self.session)
        stmt = (
            sa.select(table)
            .where(
                table.tenant_id == require_tenant_id(),
                table.model_key == model_key,
                table.field_key.in_(keys),
            )
            .order_by(table.deleted_at.asc().nulls_last(), table.id)
        )
        return list(
            (await self.session.scalars(stmt.execution_options(populate_existing=True))).all()
        )

    async def reload(self, definition_id: UUID) -> CustomFieldDefinition | None:
        """Isi terbaru dari database, dalam scope aktor; mengabaikan salinan di sesi ini."""
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(CustomFieldDefinition.id == definition_id)
        row: CustomFieldDefinition | None = await self.session.scalar(
            stmt.execution_options(populate_existing=True)
        )
        return row

    async def personal_keys(self, model_key: str) -> frozenset[str]:
        """Key bertanda data pribadi di company mana pun, juga yang nonaktif atau terhapus.

        Sama dengan aturan penyamaran di log audit (`audit.recorder.personal_keys`).
        """
        await ensure_tenant_bound(self.session)
        stmt = (
            sa.select(CustomFieldDefinition.field_key)
            .where(
                CustomFieldDefinition.tenant_id == require_tenant_id(),
                CustomFieldDefinition.model_key == model_key,
                CustomFieldDefinition.personal.is_(True),
            )
            .distinct()
        )
        return frozenset(await self.session.scalars(stmt))

    async def count(
        self, model_key: str, company_id: UUID | None, *, active_only: bool = True
    ) -> int:
        """Definisi pada satu level: tenant (`company_id` None) atau satu company."""
        await ensure_tenant_bound(self.session)
        stmt = (
            sa.select(sa.func.count())
            .select_from(CustomFieldDefinition)
            .where(
                CustomFieldDefinition.tenant_id == require_tenant_id(),
                CustomFieldDefinition.model_key == model_key,
                CustomFieldDefinition.company_id.is_(None)
                if company_id is None
                else CustomFieldDefinition.company_id == company_id,
                CustomFieldDefinition.deleted_at.is_(None),
                CustomFieldDefinition.active.is_(True) if active_only else sa.true(),
            )
        )
        return int(await self.session.scalar(stmt) or 0)


def _spec(row: CustomFieldDefinition) -> FieldSpec:
    def roles(ids: list[UUID] | None) -> frozenset[UUID] | None:
        return None if ids is None else frozenset(ids)

    return FieldSpec(
        key=row.field_key,
        field_type=row.field_type,
        config=dict(row.config),
        required=row.required,
        default_value=row.default_value,
        filterable=row.filterable,
        personal=row.personal,
        label=dict(row.label),
        help_text=dict(row.help_text),
        tab=row.tab,
        section=row.section,
        sort_order=row.sort_order,
        visible_role_ids=roles(row.visible_role_ids),
        editable_role_ids=roles(row.editable_role_ids),
        company_id=row.company_id,
        definition_id=row.id,
    )


def _role_list(ids: Sequence[UUID] | None, what: str) -> list[UUID] | None:
    if ids is None:
        return None
    if len(ids) > MAX_ROLE_IDS:
        raise DefinitionInvalid(f"{what} has too many roles")
    return sorted(set(ids))


def _short(value: str | None, what: str, limit: int) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if len(value) > limit or not is_storable(value):
        raise DefinitionInvalid(f"{what} is too long or cannot be stored")
    return value or None


class CustomFieldService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.definitions = DefinitionRepository(session)

    # ------------------------------------------------------------------ definisi (CRUD)

    @staticmethod
    def authorize(permissions: Collection[str], company_id: UUID | None) -> None:
        if FIELDS_CONFIGURE not in permissions:
            raise PermissionDenied()
        ctx = get_context()
        scope = ctx.scope if ctx is not None else None
        if company_id is None:
            if scope is None or not scope.all:
                raise ScopeDenied()  # definisi tenant memengaruhi semua company
        elif scope is None or not (scope.all or company_id in scope.full_companies):
            raise CompanyAccessDenied()  # scope cabang/gudang tidak cukup: berlaku se-company

    @staticmethod
    def _ensure_unrestricted(
        rows: Collection[CustomFieldDefinition], audience: FieldAudience
    ) -> None:
        """Field yang dibatasi untuk role lain hanya diatur Owner atau pemegang role itu. Tanpa ini
        pengatur field bisa menambahkan role-nya sendiri, atau membuat definisi baru dengan key
        yang sama, lalu membaca nilai yang disembunyikan darinya."""
        if not all(is_editable(_spec(row), audience) for row in rows):
            raise FieldRestricted()

    async def _ensure_key_unrestricted(
        self, model_key: str, field_key: str, audience: FieldAudience
    ) -> None:
        """Penjaga untuk definisi yang mulai berlaku, dibuat atau diaktifkan lagi. Nilai di record
        memakai key yang sama di semua level, jadi yang diperiksa: semua definisi yang ada, dan
        definisi terhapus terakhir di tiap level (tenant atau company) yang tidak punya lagi."""
        found = await self._governing(model_key, [field_key])
        self._ensure_unrestricted(found.get(field_key, []), audience)

    async def _governing(
        self, model_key: str, keys: Collection[str]
    ) -> dict[str, list[CustomFieldDefinition]]:
        """Definisi yang menentukan tiap key; key tanpa definisi tidak ada di hasilnya."""
        found: dict[str, dict[UUID | None, CustomFieldDefinition]] = {}
        # Terhapus dulu (terlama ke terbaru), lalu yang ada: yang terakhir di tiap level berlaku.
        for row in await self.definitions.history(model_key, keys):
            found.setdefault(row.field_key, {})[row.company_id] = row
        return {key: list(levels.values()) for key, levels in found.items()}

    async def screen_keys(
        self, model_key: str, keys: Collection[str], audience: FieldAudience | None
    ) -> tuple[frozenset[str], frozenset[str]]:
        """(key yang tak pernah didefinisikan, key yang tersembunyi dari `audience`; None = tanpa
        role). Tersembunyi = dibatasi di salah satu definisinya, company mana pun (aturan
        `_ensure_key_unrestricted`). Untuk fitur yang hasilnya bergantung pada nilai field, mis.
        syarat alur persetujuan (#330)."""
        viewer = audience or NO_ROLES
        found = await self._governing(model_key, keys)
        hidden = [
            key
            for key, rows in found.items()
            if not all(is_visible(_spec(row), viewer) for row in rows)
        ]
        return frozenset(keys) - found.keys(), frozenset(hidden)

    def can_manage(
        self,
        row: CustomFieldDefinition,
        *,
        permissions: Collection[str],
        audience: FieldAudience,
    ) -> bool:
        """Petunjuk untuk UI: aturan yang sama dengan ubah dan hapus."""
        return self.may_define(permissions, row.company_id) and is_editable(_spec(row), audience)

    def may_define(self, permissions: Collection[str], company_id: UUID | None) -> bool:
        try:
            self.authorize(permissions, company_id)
        except (PermissionDenied, ScopeDenied, CompanyAccessDenied):
            return False
        return True

    async def _lock(self, model_key: str) -> None:
        await ensure_tenant_bound(self.session)
        await self.session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"custom_field_definitions:{require_tenant_id()}:{model_key}"},
        )

    def _invalidate(self) -> None:
        self.session.info.pop(_CACHE_KEY, None)

    def _check_target(self, field_type: str, config: Mapping[str, Any]) -> None:
        if field_type == "relation" and not customizable.is_registered(config["target_model"]):
            raise DefinitionInvalid("target_model is not a customizable model")

    def _validated_spec(
        self,
        *,
        key: str,
        field_type: str,
        label: dict[str, Any],
        help_text: dict[str, Any],
        required: bool,
        default_value: Any,
        config: dict[str, Any],
        filterable: bool,
        personal: bool,
        tab: str | None,
        section: str | None,
        sort_order: int,
        visible: list[UUID] | None,
        editable: list[UUID] | None,
    ) -> FieldSpec:
        clean_config = validate_config(field_type, config)
        self._check_target(field_type, clean_config)
        if required and field_type == "file":
            raise DefinitionInvalid("file fields cannot be required")
        if not -1_000_000 <= sort_order <= 1_000_000:
            raise DefinitionInvalid("sort_order out of range")
        spec = FieldSpec(
            key=key,
            field_type=field_type,
            config=clean_config,
            required=required,
            default_value=default_value,
            filterable=filterable,
            personal=personal,
            label=validate_label(label, required_id=True, what="label"),
            help_text=validate_label(
                help_text, required_id=False, what="help_text", limit=MAX_HELP_LENGTH
            ),
            tab=_short(tab, "tab", MAX_PLACEMENT_LENGTH),
            section=_short(section, "section", MAX_PLACEMENT_LENGTH),
            sort_order=sort_order,
            visible_role_ids=None if visible is None else frozenset(visible),
            editable_role_ids=None if editable is None else frozenset(editable),
        )
        validate_default(spec)  # default harus memenuhi aturan field sendiri
        return spec

    @staticmethod
    def _values(spec: FieldSpec) -> dict[str, Any]:
        default = None if spec.default_value is None else normalize_value(spec, spec.default_value)
        return {
            "label": spec.label,
            "help_text": spec.help_text,
            "required": spec.required,
            "default_value": default,
            "config": spec.config,
            "filterable": spec.filterable,
            "personal": spec.personal,
            "tab": spec.tab,
            "section": spec.section,
            "sort_order": spec.sort_order,
            "visible_role_ids": None
            if spec.visible_role_ids is None
            else sorted(spec.visible_role_ids),
            "editable_role_ids": None
            if spec.editable_role_ids is None
            else sorted(spec.editable_role_ids),
        }

    async def create_definition(
        self, data: DefinitionCreate, *, permissions: Collection[str], audience: FieldAudience
    ) -> CustomFieldDefinition:
        self.authorize(permissions, data.company_id)
        entry = customizable.require(data.model_key)
        if data.company_id is not None and not entry.has_company:
            raise DefinitionInvalid("model does not support company definitions")
        if not FIELD_KEY_RE.fullmatch(data.field_key) or data.field_type not in FIELD_TYPES:
            raise DefinitionInvalid("invalid field_key or field_type")
        spec = self._validated_spec(
            key=data.field_key,
            field_type=data.field_type,
            label=data.label,
            help_text=data.help_text,
            required=data.required,
            default_value=data.default_value,
            config=data.config,
            filterable=data.filterable,
            personal=data.personal,
            tab=data.tab,
            section=data.section,
            sort_order=data.sort_order,
            visible=_role_list(data.visible_role_ids, "visible_role_ids"),
            editable=_role_list(data.editable_role_ids, "editable_role_ids"),
        )
        await self._lock(data.model_key)
        active = await self.definitions.same_key(data.model_key, data.field_key, deleted=False)
        for other in active:
            if other.field_type != data.field_type or (
                data.field_type == "relation"
                and other.config.get("target_model") != spec.config["target_model"]
            ):
                raise TypeMismatch()
        if not active:
            old = await self.definitions.same_key(data.model_key, data.field_key, deleted=True)
            if any(row.field_type != data.field_type for row in old):
                raise KeyReserved()
        await self._ensure_key_unrestricted(data.model_key, data.field_key, audience)
        level = (data.model_key, data.company_id)
        if await self.definitions.count(*level, active_only=False) >= MAX_STORED_PER_MODEL or (
            data.active and await self.definitions.count(*level) >= MAX_DEFINITIONS_PER_MODEL
        ):
            raise LimitExceeded()
        values = {
            "company_id": data.company_id,
            "model_key": data.model_key,
            "field_key": data.field_key,
            "field_type": data.field_type,
            "active": data.active,
            **self._values(spec),
        }
        try:
            record = await self.definitions.create(values)
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == UNIQUE_VIOLATION:
                raise CodeConflict() from exc
            raise
        self._invalidate()
        return record

    async def get_definition(
        self, definition_id: UUID, *, permissions: Collection[str]
    ) -> CustomFieldDefinition:
        if FIELDS_VIEW not in permissions and FIELDS_CONFIGURE not in permissions:
            raise PermissionDenied()
        row = await self.definitions.get(definition_id)
        if row is None:
            raise RecordNotFound()
        return row

    async def lock_definition(
        self, definition_id: UUID, *, permissions: Collection[str]
    ) -> CustomFieldDefinition:
        """Kunci tulis definisi modelnya, lalu baca ulang barisnya. Aturan dan penggabungan patch
        harus memakai baris ini: yang dibaca sebelum kunci bisa sudah dibatasi pengguna lain."""
        if FIELDS_CONFIGURE not in permissions:
            raise PermissionDenied()
        row = await self.definitions.get(definition_id)
        if row is None:
            raise RecordNotFound()  # termasuk definisi company di luar scope
        self.authorize(permissions, row.company_id)
        await self._lock(row.model_key)
        fresh = await self.definitions.reload(definition_id)
        if fresh is None:
            raise RecordNotFound()
        return fresh

    async def update_definition(
        self,
        definition_id: UUID,
        data: DefinitionUpdate,
        *,
        expected_version: int,
        permissions: Collection[str],
        audience: FieldAudience,
    ) -> CustomFieldDefinition:
        row = await self.lock_definition(definition_id, permissions=permissions)
        self._ensure_unrestricted([row], audience)
        patch = data.model_dump(exclude_unset=True)
        merged = {
            "label": row.label,
            "help_text": row.help_text,
            "required": row.required,
            "default_value": row.default_value,
            "config": row.config,
            "filterable": row.filterable,
            "personal": row.personal,
            "tab": row.tab,
            "section": row.section,
            "sort_order": row.sort_order,
            "visible_role_ids": row.visible_role_ids,
            "editable_role_ids": row.editable_role_ids,
            "active": row.active,
            **patch,
        }
        if any(merged[k] is None for k in ("active", "required", "filterable", "personal")):
            raise DefinitionInvalid("null is not allowed here")
        if row.personal and not merged["personal"]:
            raise DefinitionInvalid("personal cannot be removed")  # nilai lama akan ikut tercatat
        if merged["active"] and not row.active:
            await self._ensure_key_unrestricted(row.model_key, row.field_key, audience)
        if "config" in patch and (
            row.field_type == "relation"
            and (patch["config"] or {}).get("target_model") != row.config.get("target_model")
        ):
            raise DefinitionInvalid("target_model is immutable")
        spec = self._validated_spec(
            key=row.field_key,
            field_type=row.field_type,
            label=merged["label"],
            help_text=merged["help_text"] or {},
            required=merged["required"],
            default_value=merged["default_value"],
            config=merged["config"],
            filterable=merged["filterable"],
            personal=merged["personal"],
            tab=merged["tab"],
            section=merged["section"],
            sort_order=merged["sort_order"] if merged["sort_order"] is not None else 0,
            visible=_role_list(merged["visible_role_ids"], "visible_role_ids"),
            editable=_role_list(merged["editable_role_ids"], "editable_role_ids"),
        )
        if (
            merged["active"]
            and not row.active
            and await self.definitions.count(row.model_key, row.company_id)
            >= MAX_DEFINITIONS_PER_MODEL
        ):
            raise LimitExceeded()
        values = {**self._values(spec), "active": merged["active"]}
        updated = await self.definitions.update(
            definition_id, values, expected_version=expected_version
        )
        self._invalidate()
        return updated

    async def delete_definition(
        self,
        definition_id: UUID,
        *,
        expected_version: int,
        permissions: Collection[str],
        audience: FieldAudience,
    ) -> UUID:
        """Soft delete: nilai di JSONB tetap, key dicadangkan (ADR 0014 §11)."""
        row = await self.lock_definition(definition_id, permissions=permissions)
        self._ensure_unrestricted([row], audience)
        batch = await self.definitions.soft_delete(definition_id, expected_version=expected_version)
        self._invalidate()
        return batch

    async def usage(
        self,
        row: CustomFieldDefinition,
        *,
        permissions: Collection[str],
        audience: FieldAudience,
    ) -> int:
        """Jumlah data aktif dalam scope aktor yang terisi field ini, dibatasi `MAX_USAGE_COUNT`.
        Terisi atau tidaknya field tersembunyi juga rahasia, dan nilainya dihitung lintas company:
        semua definisi key itu harus terbuka bagi pemanggil."""
        self.authorize(permissions, row.company_id)
        await self._ensure_key_unrestricted(row.model_key, row.field_key, audience)
        entry = customizable.require(row.model_key)
        await ensure_tenant_bound(self.session)
        stmt = (
            entry.repository(self.session)
            .select()
            .where(entry.model.custom_fields.has_key(row.field_key))
        )
        if row.company_id is not None:
            stmt = stmt.where(entry.model.company_id == row.company_id)
        found = stmt.with_only_columns(entry.model.id).limit(MAX_USAGE_COUNT).subquery()
        return int(await self.session.scalar(sa.select(sa.func.count()).select_from(found)) or 0)

    async def keep_personal_marks(self, company_id: UUID) -> None:
        """Sebelum company di-purge: tanda data pribadi definisinya berlaku untuk key itu di seluruh
        tenant (ADR 0014 §14), jadi dipindah ke definisi yang tersisa, juga yang terhapus. Tanpa ini
        nilai lama di company lain masuk log audit apa adanya."""
        await ensure_tenant_bound(self.session)
        table = CustomFieldDefinition
        own = table.tenant_id == require_tenant_id(), table.company_id == company_id
        models = sa.select(table.model_key).where(*own).distinct().order_by(table.model_key)
        for model_key in (await self.session.scalars(models)).all():
            await self._lock(model_key)  # sebelum membaca: tanda bisa sedang dipasang
        marked = (
            sa.select(table.model_key, table.field_key)
            .where(*own, table.personal.is_(True))
            .distinct()
        )
        keys = [(row.model_key, row.field_key) for row in await self.session.execute(marked)]
        if not keys:
            return
        key = sa.tuple_(table.model_key, table.field_key)
        others = sa.select(table).where(
            table.tenant_id == require_tenant_id(),
            key.in_(keys),
            table.company_id.is_distinct_from(company_id),
            table.personal.is_(False),
        )
        for row in await self.session.scalars(others.execution_options(populate_existing=True)):
            row.personal = True
        await self.session.flush()
        self._invalidate()

    # ------------------------------------------------------------------ definisi efektif

    async def effective_fields(
        self, model_key: str, company_id: UUID | None
    ) -> dict[str, FieldSpec]:
        """Definisi aktif efektif: tenant + company; definisi company meng-override key sama."""
        return (await self._effective_many(model_key, {company_id}))[company_id]

    async def personal_keys(self, model_key: str) -> frozenset[str]:
        """Key data pribadi untuk seluruh tenant (`DefinitionRepository.personal_keys`)."""
        return await self.definitions.personal_keys(model_key)

    async def _effective_many(
        self, model_key: str, company_ids: Collection[UUID | None]
    ) -> dict[UUID | None, dict[str, FieldSpec]]:
        """`effective_fields` untuk beberapa company: satu query untuk yang belum di-cache."""
        entry = customizable.require(model_key)
        wanted = {c: c if entry.has_company else None for c in company_ids}
        cache: dict[Any, dict[str, FieldSpec]] = self.session.info.setdefault(_CACHE_KEY, {})
        tenant_id = require_tenant_id()
        missing = {c for c in wanted.values() if (tenant_id, model_key, c) not in cache}
        if missing:
            rows = await self.definitions.for_model(
                model_key, {c for c in missing if c is not None}
            )
            for company in missing:
                by_key = {  # tenant dulu, company menimpa
                    r.field_key: r for r in rows if r.company_id is None or r.company_id == company
                }
                cache[(tenant_id, model_key, company)] = {
                    k: _spec(r) for k, r in sorted(by_key.items()) if r.active
                }
        return {c: cache[(tenant_id, model_key, key)] for c, key in wanted.items()}

    async def describe(
        self, model_key: str, company_id: UUID | None, access: FieldAudience
    ) -> list[dict[str, Any]]:
        """Metadata field efektif yang terlihat actor, terurut (tab, section, sort_order, key)."""
        specs = await self.effective_fields(model_key, company_id)
        visible = [s for s in specs.values() if is_visible(s, access)]
        visible.sort(key=lambda s: (s.tab or "", s.section or "", s.sort_order, s.key))
        return [
            {
                "key": s.key,
                "type": s.field_type,
                "label": dict(s.label),
                "help_text": dict(s.help_text),
                "required": s.required,
                "default_value": s.default_value,
                "config": dict(s.config),
                "filterable": s.filterable,
                "editable": is_editable(s, access),
                "tab": s.tab,
                "section": s.section,
                "sort_order": s.sort_order,
            }
            for s in visible
        ]

    # ------------------------------------------------------------------ nilai

    async def prepare_write(
        self,
        model_key: str,
        company_id: UUID | None,
        incoming: Mapping[str, Any],
        existing: Mapping[str, Any] | None,
        access: FieldAudience,
        *,
        record_id: UUID | None = None,
    ) -> ValidatedCustomFields:
        """Validasi tulis → `ValidatedCustomFields` penuh (nilai lama digabung), atau
        `CustomFieldsInvalid` berisi semua temuan. `existing` None = create (default diterapkan);
        `record_id` dibutuhkan hanya untuk nilai `file` (lampiran harus milik record ini)."""
        specs = await self.effective_fields(model_key, company_id)
        final: dict[str, Any] = dict(existing or {})
        issues: list[FieldIssue] = []
        if len(incoming) > MAX_INCOMING_KEYS:
            raise CustomFieldsInvalid([FieldIssue(None, "too_large")])
        refs: dict[str, str] = {}  # key → uuid (relation/file) yang perlu dicek ke DB
        bad: set[str] = set()
        for key in sorted(incoming):
            spec = specs.get(key)
            if spec is None or not is_editable(spec, access):
                issues.append(FieldIssue(key, "unknown"))  # tanpa oracle: sama untuk semua sebab
                bad.add(key)
                continue
            raw = incoming[key]
            if raw is None:
                final.pop(key, None)
                continue
            try:
                value = normalize_value(spec, raw)
            except ValueIssue as exc:
                issues.append(FieldIssue(key, exc.code))
                bad.add(key)
                continue
            final[key] = value
            if spec.field_type in ("relation", "file"):
                refs[key] = value
        if existing is None:
            for key, spec in specs.items():
                if key not in incoming and spec.default_value is not None:
                    try:
                        final[key] = normalize_value(spec, spec.default_value)
                    except ValueIssue:
                        continue  # default usang (opsi dihapus): lewati, required memutuskan
        entry = customizable.require(model_key)
        own_company = scope_columns(entry.model).get("company") == "id"  # mis. org.company
        owner = record_id if own_company else (company_id if entry.has_company else None)
        for key, bad_ref in await self._invalid_refs(
            specs, refs, model_key, owner, own_company or owner is not None, record_id
        ):
            issues.append(FieldIssue(key, bad_ref))
            bad.add(key)
            final.pop(key, None)
        for key, spec in specs.items():
            if (
                spec.required
                and key not in bad
                and is_editable(spec, access)
                and is_empty(final.get(key))
            ):
                issues.append(FieldIssue(key, "required"))
        if len(json.dumps(final, separators=(",", ":"), ensure_ascii=False).encode()) > (
            MAX_SERIALIZED_BYTES
        ):
            issues.append(FieldIssue(None, "too_large"))
        if issues:
            raise CustomFieldsInvalid(issues)
        return ValidatedCustomFields.trusted(final)

    async def _visible_targets(
        self, target_model: str, ids: Collection[str]
    ) -> dict[str, UUID | None] | None:
        """id → company_id target yang terlihat actor (tenant + scope + belum dihapus)."""
        entry = customizable.get(target_model)
        if entry is None:
            return None
        await ensure_tenant_bound(self.session)
        repo = entry.repository(self.session)
        stmt = repo.select().where(entry.model.id.in_([UUID(i) for i in ids]))
        rows = (await self.session.scalars(stmt)).all()
        column = scope_columns(entry.model).get("company")
        return {str(r.id): getattr(r, column) if column else None for r in rows}

    async def _invalid_refs(
        self,
        specs: Mapping[str, FieldSpec],
        refs: Mapping[str, str],
        model_key: str,
        owner: UUID | None,
        enforce_company: bool,
        record_id: UUID | None,
    ) -> list[tuple[str, str]]:
        bad: list[tuple[str, str]] = []
        by_target: dict[str, list[str]] = {}
        files: dict[str, str] = {}
        for key, value in refs.items():
            spec = specs[key]
            if spec.field_type == "file":
                files[key] = value
            else:
                by_target.setdefault(spec.config["target_model"], []).append(key)
        for target, keys in by_target.items():
            found = await self._visible_targets(target, {refs[k] for k in keys})
            for key in keys:
                target_owner = None if found is None else found.get(refs[key], False)
                if (
                    found is None
                    or target_owner is False
                    or (enforce_company and target_owner is not None and target_owner != owner)
                ):
                    bad.append((key, "reference_invalid"))
        if files:
            ok: set[str] = set()
            if record_id is not None:
                await ensure_tenant_bound(self.session)
                stmt = sa.select(Attachment.id).where(
                    Attachment.tenant_id == require_tenant_id(),
                    Attachment.deleted_at.is_(None),
                    Attachment.status == STATUS_READY,
                    Attachment.parent_model == model_key,
                    Attachment.parent_id == record_id,
                    Attachment.id.in_([UUID(v) for v in files.values()]),
                )
                ok = {str(i) for i in (await self.session.scalars(stmt)).all()}
            bad += [(k, "reference_invalid") for k, v in files.items() if v not in ok]
        return bad

    async def serialize(
        self,
        model_key: str,
        company_id: UUID | None,
        stored: Mapping[str, Any],
        access: FieldAudience,
    ) -> dict[str, Any]:
        """Nilai untuk actor: hanya key dengan definisi aktif yang terlihat; relasi ke target yang
        tak terlihat actor → `None`. Nilai tersembunyi/yatim tidak pernah keluar."""
        return (await self.serialize_many(model_key, [(company_id, stored)], access))[0]

    async def serialize_many(
        self,
        model_key: str,
        rows: Sequence[tuple[UUID | None, Mapping[str, Any]]],
        access: FieldAudience,
    ) -> list[dict[str, Any]]:
        """`serialize` untuk satu halaman `(company_id, nilai)`: satu query definisi dan satu query
        per model target relasi, berapa pun jumlah barisnya; tanpa query bila semua nilai kosong."""
        companies = {company for company, stored in rows if stored}
        if not companies:
            return [{} for _ in rows]
        effective = await self._effective_many(model_key, companies)
        out: list[dict[str, Any]] = []
        by_target: dict[str, list[tuple[dict[str, Any], str]]] = {}
        for company, stored in rows:
            specs = effective[company] if stored else {}
            values = {
                k: stored[k] for k in sorted(stored) if k in specs and is_visible(specs[k], access)
            }
            out.append(values)
            for key, value in values.items():
                if specs[key].field_type == "relation" and isinstance(value, str):
                    by_target.setdefault(specs[key].config["target_model"], []).append(
                        (values, key)
                    )
        for target, refs in by_target.items():
            found = await self._visible_targets(target, {values[key] for values, key in refs})
            for values, key in refs:
                if found is None or values[key] not in found:
                    values[key] = None
        return out

    async def filter_criteria(
        self,
        model_key: str,
        company_id: UUID | None,
        filters: Sequence[tuple[str, str, Any]],
        access: FieldAudience,
        *,
        from_query: bool = False,
    ) -> sa.ColumnElement[bool]:
        """`from_query=True`: nilai masih teks query string (`filter[cf.<key>][<op>]=...`)."""
        entry = customizable.require(model_key)
        if any(FIELD_KEY_RE.fullmatch(key) is None for key, _, _ in filters):
            raise NotFilterable()  # key mentah dari klien (mis. ber-NUL) tak sampai ke query
        specs = await self.effective_fields(model_key, company_id)
        if company_id is None and entry.has_company and filters:
            # Tanpa company terpilih hanya definisi tenant yang berlaku; override company yang
            # menonaktifkan/menyembunyikan/menutup filter key itu → ditolak (bukan oracle).
            rows = await self.definitions.company_overrides(model_key, {f[0] for f in filters})
            for row in rows:
                spec = _spec(row)
                if not (row.active and row.filterable and is_visible(spec, access)):
                    raise NotFilterable()
        clauses = [
            custom_filter_criteria(entry.model, specs, access, filters, from_query=from_query)
        ]
        # Relasi ke target yang tak terlihat actor dibaca sebagai `null` (`serialize`), jadi filter
        # atasnya juga tak boleh cocok: tanpa ini, filter membocorkan apa yang disembunyikan baca.
        for key, op, raw in filters:
            if specs[key].field_type != "relation":
                continue
            values = (raw.split(",") if from_query else raw) if op == "in" else [raw]
            ids = [parse_uuid(v) for v in values]  # sudah tervalidasi di atas
            found = await self._visible_targets(specs[key].config["target_model"], ids) or {}
            visible = [entry.model.custom_fields.contains({key: i}) for i in ids if i in found]
            clauses.append(sa.or_(*visible) if visible else sa.false())
        return sa.and_(*clauses)
