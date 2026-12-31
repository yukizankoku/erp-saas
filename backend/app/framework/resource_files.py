"""Impor dan ekspor generik untuk sumber daya terdaftar (CORE-IMX, ADR 0015 & 0021)."""

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from fastapi import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordNotFound
from app.framework.list_export import (
    ExportAccess,
    ExportParams,
    complete_rows,
    export_slot,
    plan_export,
    render_export,
)
from app.framework.list_import import ImportAccess
from app.framework.list_query import CUSTOM_PREFIX, ListParams
from app.framework.resource import read_records
from app.framework.resource_registry import reference_labels, references_of, resources
from app.framework.resource_schemas import RecordRead


async def export_resource(
    session: AsyncSession,
    access: ExportAccess,
    model_key: str,
    params: ListParams,
    export: ExportParams,
    **parents: UUID | None,
) -> Response:
    """`parents` = filter induk endpoint daftar (`company_id`, `branch_id`). Kolom rujukan memuat
    nama target, bukan UUID."""
    async with export_slot(session):
        resource = resources.require(model_key)
        plan = await plan_export(
            session,
            access,
            model_key,
            params,
            export,
            resource.labels,
            company_id=parents.get("company_id"),
        )
        records = complete_rows(
            await resource.service(session).list(
                plan.params, access.permissions, access=access, **parents
            )
        )
        schema: Any = resource.ui.read_schema
        out: list[RecordRead] = await read_records(schema, records, session, access)
        names = {
            column: await reference_labels(session, key, {getattr(r, column) for r in records})
            for column, key in references_of(resource.model).items()
        }
        rows = []
        for item in out:
            row = item.model_dump()
            custom = row.pop("custom_fields")
            row |= {column: found.get(row[column]) for column, found in names.items()}
            rows.append(row | {f"{CUSTOM_PREFIX}{k}": v for k, v in custom.items()})
        return await render_export(session, plan, rows)


class ResourceImport:
    """`ImportAdapter` untuk sumber daya terdaftar. Rujukan dicari lewat kode dulu, lalu nama
    persis, dan hanya di antara yang ada dalam scope pemanggil (company aktif bila dipilih)."""

    def __init__(self, session: AsyncSession, access: ImportAccess, model_key: str) -> None:
        self.session, self.access, self.model_key = session, access, model_key
        self.resource = resources.require(model_key)
        self.labels = self.resource.labels
        self.examples = self.resource.examples
        self.references = references_of(self.resource.model)
        in_company = "company_id" in self.references
        # Rincian (`__inherits__`) tidak pindah induk: induknya ikut jadi kunci pencocok.
        inherits = getattr(self.resource.model, "__inherits__", None)
        parent = () if inherits is None else (inherits[0],)
        self.keys: tuple[str, ...] = ("company_id", *parent, "code") if in_company else ("code",)
        active = access.company_id if in_company else None
        self.defaults: Mapping[str, Any] = {} if active is None else {"company_id": active}
        self._targets: dict[str, _Lookup] = {}
        self._existing: dict[tuple[Any, ...], tuple[UUID, int]] = {}

    async def _rows(
        self, repository: type[Any], columns: Sequence[Any], criterion: sa.ColumnElement[bool]
    ) -> list[Any]:
        stmt = repository(self.session).select().where(criterion).with_only_columns(*columns)
        return list((await self.session.execute(stmt)).all())

    async def prepare(self, texts: Mapping[str, Collection[str]]) -> None:
        await ensure_tenant_bound(self.session)
        for column, key in self.references.items():
            names = texts.get(column)
            if not names:
                continue
            target = resources.require(key)
            model, title = target.model, getattr(target.model, target.ui.title_field)
            parent = getattr(model, "company_id", sa.null())
            rows = await self._rows(
                target.repository,
                (model.id, parent, model.code, title),
                sa.or_(model.code.in_(names), title.in_(names)),
            )
            if column == "company_id" and (active := self.access.company_id) is not None:
                rows = [row for row in rows if row[0] == active]
            self._targets[column] = _Lookup(rows)
        model = self.resource.model
        keys = [getattr(model, k) for k in self.keys]
        found = await self._rows(
            self.resource.repository,
            (model.id, model.version, *keys),
            model.code.in_(texts["code"]),
        )
        self._existing = {tuple(row[2:]): (row[0], row[1]) for row in found}

    def resolve(self, column: str, text: str, values: Mapping[str, Any]) -> Sequence[UUID]:
        target = resources.require(self.references[column]).model
        parent = values.get("company_id") if hasattr(target, "company_id") else None
        return self._targets[column].find(parent, text) if column in self._targets else ()

    def _key(self, values: Mapping[str, Any]) -> tuple[Any, ...]:
        return tuple(values[k] for k in self.keys)

    def exists(self, keys: Mapping[str, Any]) -> bool:
        return self._key(keys) in self._existing

    async def create(self, values: dict[str, Any], custom: dict[str, Any]) -> None:
        schema: Any = self.resource.ui.create_schema
        data = schema(**values, custom_fields=custom)
        await self.resource.service(self.session).create(data, access=self.access)

    async def update(self, values: dict[str, Any], custom: dict[str, Any]) -> None:
        found = self._existing.get(self._key(values))
        if found is None:  # pragma: no cover - `exists` sudah memastikan
            raise RecordNotFound()
        changes = {k: v for k, v in values.items() if k not in self.keys}
        if custom:
            changes["custom_fields"] = custom
        if changes:
            schema: Any = self.resource.ui.update_schema
            await self.resource.service(self.session).update(
                found[0], schema(**changes), expected_version=found[1], access=self.access
            )


class _Lookup:
    """Cari (induk, kode), lalu (induk, nama persis). Dipakai per baris, jadi terindeks."""

    def __init__(self, rows: Iterable[Sequence[Any]]) -> None:
        self._codes: defaultdict[tuple[UUID | None, str], list[UUID]] = defaultdict(list)
        self._names: defaultdict[tuple[UUID | None, str], list[UUID]] = defaultdict(list)
        for record_id, parent, code, name in rows:
            self._codes[parent, code].append(record_id)
            self._names[parent, name].append(record_id)

    def find(self, parent: UUID | None, text: str) -> list[UUID]:
        return self._codes.get((parent, text)) or self._names.get((parent, text), [])
