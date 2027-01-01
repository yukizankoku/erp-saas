"""Service metadata model: otorisasi per entitas, custom field, ETag (ADR 0019 §2).

Penyaringan aksi/field per permission dilakukan `build_meta` (tidak diduplikasi di sini).
"""

import hashlib
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.modules.registry import ModuleRegistry
from app.core.plans.service import ARCHIVED_STATUSES, EntitlementService
from app.framework.custom_fields.field_types import DEFAULT_TEXT_LENGTH
from app.framework.resource_registry import resources
from app.framework.ui_meta import (
    META_VERSION,
    build_meta,
    filter_ops,
    meta_fingerprint,
    permission_code,
    ui_models,
)
from app.modules.enablement.service import ModuleService
from app.modules.iam.access import AccessContext
from app.modules.meta.errors import MetaModelUnknown
from app.modules.meta.ports import CustomFieldDef, CustomFieldSet, CustomFieldSource


@dataclass(frozen=True, slots=True)
class MetaResult:
    etag: str
    meta: dict[str, Any] | None  # None = klien sudah memegang versi terbaru (304)


def _digest(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode())
        h.update(b"\x00")
    return h.hexdigest()[:32]


def make_etag(
    key: str, permissions: frozenset[str], company_id: UUID | None, cf_marker: str
) -> str:
    digest = _digest(
        str(META_VERSION),
        key,
        meta_fingerprint(key),
        ",".join(sorted(permissions)),
        str(company_id) if company_id else "",
        cf_marker,
    )
    return f'W/"{digest}"'


def etag_matches(header: str | None, etag: str) -> bool:
    """`If-None-Match` (perbandingan lemah): daftar tag atau `*`."""
    if not header:
        return False
    weak = etag.removeprefix("W/")
    for raw in header.split(","):
        tag = raw.strip()
        if tag == "*" or tag.removeprefix("W/") == weak:
            return True
    return False


def _custom_meta(d: CustomFieldDef) -> dict[str, Any]:
    out: dict[str, Any] = {
        "key": f"cf.{d.key}",
        "label": {"id": d.label_id, "en": d.label_en},
        "type": d.type,
        "required": d.required,
        "readOnly": d.read_only,
        "listDefault": False,
        "searchable": False,
        "sortable": False,
        "filterable": d.filterable,
        "groupable": False,
        "custom": True,
    }
    if d.filterable:
        out["filterOps"] = list(d.filter_ops or filter_ops(d.type))
    if d.type == "select":
        out["options"] = [
            {"value": o.value, "label": {"id": o.label_id, "en": o.label_en}} for o in d.options
        ]
    if d.multiple:
        out["multiple"] = True
    if d.max_length is not None:
        out["maxLength"] = d.max_length
        if d.max_length > DEFAULT_TEXT_LENGTH:
            out["widget"] = "textarea"
    if d.scale is not None:
        out["scale"] = d.scale
    if d.currency is not None:
        out["currency"] = d.currency
    if d.default is not None:
        out["defaultValue"] = d.default
    if d.personal:
        out["personal"] = True
    if d.ref_model is not None:
        pair = ui_models().get(d.ref_model)
        out["ref"] = {"model": d.ref_model, "labelField": pair[0].title_field if pair else "id"}
    return out


async def authorize_model(
    session: AsyncSession, registry: ModuleRegistry, access: AccessContext, key: str
) -> None:
    """Key tak dikenal / tanpa `view` / modul nonaktif → `MetaModelUnknown` yang sama.

    Dipakai juga modul lain yang bekerja per model (mis. saved view).
    """
    pair = ui_models().get(key)
    if pair is None or permission_code(pair[0], "view") not in access.permissions:
        raise MetaModelUnknown()
    module = key.partition(".")[0]
    manifest = registry.get(module)
    if manifest is None or manifest.core:
        return
    active_company = access.company_id
    service = ModuleService(session, registry)
    if module not in await service.enabled_modules(active_company, strict_unscoped=True):
        raise MetaModelUnknown()


async def export_sources(
    session: AsyncSession, registry: ModuleRegistry, access: AccessContext
) -> tuple[bool, list[tuple[str, str]]]:
    """(tenant diarsipkan?, (key, base) yang bisa diekspor pemanggil), untuk unduh data tanpa
    menu/metadata (CORE-IMX-01). Syaratnya sama dengan rute ekspor: izin `export` + `view` dan
    modul aktif; tanpa company terpilih modul diperiksa fail-closed (`strict_unscoped`)."""
    company = access.company_id
    modules = ModuleService(session, registry)
    enabled = await modules.enabled_modules(company, strict_unscoped=True)
    items: list[tuple[str, str]] = []
    for key in sorted(resources):
        ui = resources.require(key).ui
        needed = {permission_code(ui, action) for action in ("view", "export")}
        module = key.partition(".")[0]
        manifest = registry.get(module)
        if needed <= access.permissions and (
            manifest is None or manifest.core or module in enabled
        ):
            items.append((key, ui.endpoints.base))
    status = (await EntitlementService(session).current()).status
    return status in ARCHIVED_STATUSES, items


class MetaService:
    def __init__(
        self, session: AsyncSession, registry: ModuleRegistry, custom: CustomFieldSource
    ) -> None:
        self.session = session
        self.registry = registry
        self.custom = custom

    async def get(
        self, access: AccessContext, key: str, if_none_match: str | None = None
    ) -> MetaResult:
        await authorize_model(self.session, self.registry, access, key)
        cf: CustomFieldSet = await self.custom.definitions(
            key, company_id=access.company_id, audience=access
        )
        etag = make_etag(key, access.permissions, access.company_id, cf.marker)
        if etag_matches(if_none_match, etag):
            return MetaResult(etag, None)
        meta = build_meta(key, access.permissions)
        meta["fields"] = [*meta["fields"], *(_custom_meta(d) for d in cf.fields)]
        return MetaResult(etag, meta)
