"""Role yang membatasi field kustom aktif tidak boleh dihapus (#271): field itu akan hilang bagi
semua orang selain Owner."""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.custom_fields.models import CustomFieldDefinition
from app.modules.iam.role_usage import register_role_usage


async def role_in_custom_field(session: AsyncSession, role_id: UUID) -> bool:
    tenant_id = await ensure_tenant_bound(session)
    role = sa.literal(role_id, sa.Uuid)
    used = sa.select(CustomFieldDefinition.id).where(
        CustomFieldDefinition.tenant_id == tenant_id,
        CustomFieldDefinition.active,
        CustomFieldDefinition.deleted_at.is_(None),
        sa.or_(
            role == sa.any_(CustomFieldDefinition.visible_role_ids),
            role == sa.any_(CustomFieldDefinition.editable_role_ids),
        ),
    )
    return bool(await session.scalar(sa.select(used.exists())))


def register_custom_field_role_usage() -> None:
    register_role_usage("custom_field", role_in_custom_field)
