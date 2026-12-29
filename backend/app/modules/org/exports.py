"""Ekspor daftar perusahaan, cabang, dan gudang (CORE-IMX-01)."""

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from fastapi import Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.framework.list_export import (
    ExportParams,
    FieldLabels,
    complete_rows,
    export_slot,
    plan_export,
    render_export,
)
from app.framework.list_query import CUSTOM_PREFIX, ListParams
from app.framework.resource import read_custom_fields
from app.modules.iam.access import AccessContext
from app.modules.org.schemas import BranchRead, CompanyRead, WarehouseRead
from app.modules.org.services import (
    BranchService,
    CompanyService,
    WarehouseService,
    branch_labels,
    company_labels,
)

# Harus sama dengan `field.<model>.<field>` di packages/i18n (dijaga test).
FIELD_LABELS: Mapping[str, FieldLabels] = {
    "org.company": {
        "code": ("Kode", "Code"),
        "legal_name": ("Nama badan hukum", "Legal name"),
        "npwp": ("NPWP", "Tax ID (NPWP)"),
        "address": ("Alamat", "Address"),
        "functional_currency": ("Mata uang fungsional", "Functional currency"),
        "timezone": ("Zona waktu", "Time zone"),
        "default_language": ("Bahasa default", "Default language"),
        "fiscal_year_start_month": ("Bulan awal tahun fiskal", "Fiscal year start month"),
        "created_at": ("Dibuat", "Created"),
        "updated_at": ("Diubah", "Updated"),
    },
    "org.branch": {
        "company_id": ("Perusahaan", "Company"),
        "code": ("Kode", "Code"),
        "name": ("Nama", "Name"),
        "address": ("Alamat", "Address"),
        "timezone": ("Zona waktu", "Time zone"),
        "created_at": ("Dibuat", "Created"),
        "updated_at": ("Diubah", "Updated"),
    },
    "org.warehouse": {
        "company_id": ("Perusahaan", "Company"),
        "branch_id": ("Cabang", "Branch"),
        "code": ("Kode", "Code"),
        "name": ("Nama", "Name"),
        "created_at": ("Dibuat", "Created"),
        "updated_at": ("Diubah", "Updated"),
    },
}

_SERVICES: Mapping[str, tuple[type[Any], type[BaseModel]]] = {
    "org.company": (CompanyService, CompanyRead),
    "org.branch": (BranchService, BranchRead),
    "org.warehouse": (WarehouseService, WarehouseRead),
}


async def _reference_labels(
    session: AsyncSession, model_key: str, records: Sequence[Any]
) -> dict[str, dict[UUID, str]]:
    """Kolom referensi → nama target; ekspor memuat nama, bukan UUID."""
    if model_key == "org.company":
        return {}
    labels = {"company_id": await company_labels(session, records)}
    if model_key == "org.warehouse":
        labels["branch_id"] = await branch_labels(session, records)
    return labels


async def export_records(
    session: AsyncSession,
    access: AccessContext,
    model_key: str,
    params: ListParams,
    export: ExportParams,
    **parents: UUID | None,
) -> Response:
    """`parents` = filter induk endpoint daftar (`company_id`, `branch_id`)."""
    async with export_slot(session):
        service, schema = _SERVICES[model_key]
        plan = await plan_export(
            session,
            access,
            model_key,
            params,
            export,
            FIELD_LABELS[model_key],
            company_id=parents.get("company_id"),
        )
        records = complete_rows(
            await service(session).list(plan.params, access.permissions, access=access, **parents)
        )
        custom = await read_custom_fields(session, records, access)
        refs = await _reference_labels(session, model_key, records)
        rows = []
        for record, extra in zip(records, custom, strict=True):
            row = schema.model_validate(record).model_dump()
            for field, names in refs.items():
                row[field] = names.get(row[field])
            rows.append(row | {f"{CUSTOM_PREFIX}{k}": v for k, v in extra.items()})
        return await render_export(session, plan, rows)
