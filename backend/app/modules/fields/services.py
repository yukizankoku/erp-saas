"""Definisi field kustom untuk layar pengaturan (#318, ADR 0014 §14).

Lapisan di atas `CustomFieldService`: jenis data yang boleh diatur pemanggil, company aktif, dan
role yang masih ada. Aturan definisi, izin, scope, dan field yang dibatasi ada di framework.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.framework.custom_fields.errors import DefinitionInvalid, ModelInvalid
from app.framework.custom_fields.models import CustomFieldDefinition
from app.framework.custom_fields.registry import Customizable, customizable
from app.framework.custom_fields.service import (
    MAX_USAGE_COUNT,
    CustomFieldService,
    DefinitionCreate,
    DefinitionUpdate,
)
from app.framework.errors import RecordNotFound
from app.framework.repository import Page
from app.modules.approval.field_usage import flows_using_field
from app.modules.enablement.service import ModuleService
from app.modules.fields.schemas import DefinitionRead, DefinitionUsage
from app.modules.iam.access import AccessContext, match_active_company
from app.modules.iam.services import lock_active_roles


class FieldDefinitionService:
    def __init__(self, session: AsyncSession, access: AccessContext) -> None:
        self.session = session
        self.access = access
        self.fields = CustomFieldService(session)

    def read(self, row: CustomFieldDefinition) -> DefinitionRead:
        can_manage = self.fields.can_manage(
            row, permissions=self.access.permissions, audience=self.access
        )
        return DefinitionRead.model_validate(row).model_copy(update={"can_manage": can_manage})

    def can_create(self, company_id: UUID | None) -> bool:
        return self.fields.may_define(self.access.permissions, company_id)

    async def models(self) -> dict[str, Customizable]:
        """Jenis data yang boleh dilihat pemanggil dan modulnya aktif."""
        modules = ModuleService(self.session)
        enabled = await modules.enabled_modules(self.access.company_id, strict_unscoped=True)
        return {
            e.key: e
            for e in sorted(customizable.entries(), key=lambda e: e.key)
            if f"{e.key}.view" in self.access.permissions and e.key.partition(".")[0] in enabled
        }

    async def search(
        self,
        *,
        model_key: str | None,
        company_id: UUID | None,
        active: bool | None,
        page: int,
        page_size: int,
    ) -> Page[CustomFieldDefinition]:
        allowed = set(await self.models())
        return await self.fields.definitions.search(
            allowed if model_key is None else allowed & {model_key},
            only_company=company_id,
            active_company=self.access.company_id,
            active=active,
            page=page,
            page_size=page_size,
        )

    async def get(self, definition_id: UUID) -> CustomFieldDefinition:
        row = await self.fields.get_definition(definition_id, permissions=self.access.permissions)
        other_company = self.access.company_id is not None and row.company_id not in (
            None,
            self.access.company_id,
        )
        if other_company or row.model_key not in await self.models():
            raise RecordNotFound()
        return row

    async def _ensure_roles(self, *role_ids: list[UUID] | None) -> None:
        """Role wajib ada; barisnya terkunci supaya tidak terhapus bersamaan (#271)."""
        wanted = {r for ids in role_ids for r in ids or ()}
        if await lock_active_roles(self.session, wanted) != wanted:
            raise DefinitionInvalid("unknown role")

    async def create(self, data: DefinitionCreate) -> CustomFieldDefinition:
        if data.company_id is not None:
            match_active_company(self.access, data.company_id)
        self.fields.authorize(self.access.permissions, data.company_id)
        allowed = await self.models()
        target = data.config.get("target_model") if data.field_type == "relation" else None
        if data.model_key not in allowed or (isinstance(target, str) and target not in allowed):
            raise ModelInvalid()
        await self._ensure_roles(data.visible_role_ids, data.editable_role_ids)
        return await self.fields.create_definition(
            data, permissions=self.access.permissions, audience=self.access
        )

    async def update(
        self, definition_id: UUID, data: DefinitionUpdate, *, expected_version: int
    ) -> CustomFieldDefinition:
        await self.get(definition_id)
        row = await self.fields.lock_definition(definition_id, permissions=self.access.permissions)
        sent = data.model_fields_set
        if sent & {"visible_role_ids", "editable_role_ids", "active"}:
            # Mengaktifkan lagi definisi lama: role yang tersimpan mungkin sudah dihapus.
            await self._ensure_roles(
                data.visible_role_ids if "visible_role_ids" in sent else row.visible_role_ids,
                data.editable_role_ids if "editable_role_ids" in sent else row.editable_role_ids,
            )
        return await self.fields.update_definition(
            definition_id,
            data,
            expected_version=expected_version,
            permissions=self.access.permissions,
            audience=self.access,
        )

    async def delete(self, definition_id: UUID, *, expected_version: int) -> None:
        await self.get(definition_id)
        await self.fields.delete_definition(
            definition_id,
            expected_version=expected_version,
            permissions=self.access.permissions,
            audience=self.access,
        )

    async def usage(self, definition_id: UUID) -> DefinitionUsage:
        row = await self.get(definition_id)
        count = await self.fields.usage(
            row, permissions=self.access.permissions, audience=self.access
        )
        flows = await flows_using_field(self.session, row.model_key, row.field_key, row.company_id)
        return DefinitionUsage(count=count, capped=count >= MAX_USAGE_COUNT, flows=flows)
