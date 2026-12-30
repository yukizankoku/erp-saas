"""Adapter `CustomFieldSource` di atas definisi field kustom (ADR 0014, ADR 0019 §2, #192).

Definisi efektif company aktif (tenant + company, override company) lewat `CustomFieldService`,
hanya yang terlihat oleh role pemanggil; `editable_role_ids` → `read_only`. Tipe field kustom
dipetakan ke tipe metadata; `file` dilewati (tanpa tipe metadata — lampiran lewat panel).
`marker` = digest isi field yang dikirim, sehingga ETag berubah tepat saat metadata pemanggil
berubah.
"""

import hashlib
import json
from collections.abc import Set
from dataclasses import asdict
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.framework.audit.redaction import is_sensitive_name
from app.framework.custom_fields.field_types import DEFAULT_TEXT_LENGTH, FieldSpec
from app.framework.custom_fields.registry import customizable
from app.framework.custom_fields.service import CustomFieldService
from app.framework.custom_fields.visibility import FieldAudience, is_editable, is_visible
from app.modules.meta.ports import CustomFieldDef, CustomFieldSet, CustomOption

_TYPES = {
    "text": "text",
    "integer": "number",
    "decimal": "number",
    "money": "money",
    "date": "date",
    "datetime": "datetime",
    "boolean": "boolean",
    "choice": "select",
    "multi_choice": "select",
    "relation": "reference",
}


def _label(raw: dict[str, str]) -> tuple[str, str]:
    label_id = raw.get("id", "")
    return label_id, raw.get("en") or label_id


def to_def(
    spec: FieldSpec, audience: FieldAudience, personal: Set[str] = frozenset()
) -> CustomFieldDef | None:
    meta_type = _TYPES.get(spec.field_type)
    if meta_type is None:
        return None
    label_id, label_en = _label(spec.label)
    options = tuple(
        CustomOption(o["value"], *_label(o.get("label", {})))
        for o in spec.config.get("options", ())
    )
    multiple = spec.field_type == "multi_choice"
    return CustomFieldDef(
        key=spec.key,
        label_id=label_id,
        label_en=label_en,
        type=meta_type,
        required=spec.required,
        read_only=not is_editable(spec, audience),
        filterable=spec.filterable,
        options=options,
        multiple=multiple,
        ref_model=spec.config.get("target_model") if spec.field_type == "relation" else None,
        filter_ops=("contains",) if multiple else ("eq", "in"),
        max_length=spec.config.get("max_length", DEFAULT_TEXT_LENGTH)
        if spec.field_type == "text"
        else None,
        scale=0 if spec.field_type == "integer" else spec.config.get("scale"),
        currency=spec.config.get("currency"),
        default=spec.default_value,
        # Aturan yang sama dengan penyamaran di log audit.
        personal=spec.key in personal or is_sensitive_name(spec.key),
    )


def _marker(fields: list[CustomFieldDef]) -> str:
    raw = json.dumps([asdict(f) for f in fields], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


class CustomFieldsMetaSource:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def definitions(
        self, model_key: str, *, company_id: UUID | None, audience: FieldAudience
    ) -> CustomFieldSet:
        if not customizable.is_registered(model_key):
            return CustomFieldSet()
        service = CustomFieldService(self.session)
        specs = await service.effective_fields(model_key, company_id)
        personal = await service.personal_keys(model_key) if specs else frozenset()
        visible = sorted(
            (s for s in specs.values() if is_visible(s, audience)),
            key=lambda s: (s.tab or "", s.section or "", s.sort_order, s.key),
        )
        fields = [d for s in visible if (d := to_def(s, audience, personal)) is not None]
        return CustomFieldSet(tuple(fields), _marker(fields) if fields else "")
