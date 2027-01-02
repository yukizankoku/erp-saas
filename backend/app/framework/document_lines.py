"""Baris dokumen yang disimpan bersama dokumennya (ADR 0024).

`lines` dari klien = keadaan akhir lengkap: `id` yang cocok diperbarui (hanya kolom yang berbeda),
tanpa `id` = baris baru, baris lama yang tidak disebut = soft delete. Urutan array = urutan baris.
Penguncian, status persetujuan/terposting, dan versi dokumen dijaga `framework.documents`.
Kelas ini berdiri sendiri: dipakai `ResourceService`, dan boleh dipakai service tulisan tangan.

Urutan pemakaian: `load` → `draft` → `check_references` → isi kolom `computed` pada `rows` →
`writer` sebagai `attach` di `TenantRepository.create/update`.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import LineIssue, RecordLinesInvalid
from app.framework.record import SYSTEM_COLUMNS, BaseRecord
from app.framework.recycle import mark_deleted, owners_of, record_models
from app.framework.resource_registry import reference_labels, resources
from app.framework.scope import company_of
from app.framework.ui_meta import LinesUI

# Diisi kelas ini sendiri, bukan dari input atau kait modul.
_MANAGED = SYSTEM_COLUMNS | {"id", "custom_fields", "company_id", "position"}


def line_model(spec: LinesUI) -> type[BaseRecord]:
    return record_models()[spec.table]


def line_parent_column(document: type[BaseRecord], line: type[BaseRecord]) -> str:
    """Atribut FK baris ke dokumennya (`__recycle_children__`)."""
    found = [fk for parent, fk in owners_of(line) if parent is document]
    if len(found) != 1:
        raise ValueError(f"{line.__name__} needs exactly one line FK to {document.__name__}")
    return found[0]


def line_columns(document: type[BaseRecord], line: type[BaseRecord]) -> tuple[str, ...]:
    """Kolom data baris: yang diisi klien atau kait modul."""
    skip = _MANAGED | {line_parent_column(document, line)}
    return tuple(a.key for a in sa.inspect(line).column_attrs if a.key not in skip)


@dataclass(frozen=True, slots=True)
class LineSet:
    """Keadaan akhir yang akan disimpan. `rows[i]` sejajar dengan `sources[i]` (None = baru)."""

    rows: list[dict[str, Any]]
    sources: tuple[Any, ...]
    removed: tuple[Any, ...]
    reordered: bool  # False = klien tidak mengirim `lines`: urutan tidak disentuh


class DocumentLines:
    def __init__(self, session: AsyncSession, document: type[BaseRecord], spec: LinesUI) -> None:
        self.session, self.spec = session, spec
        self.model: Any = line_model(spec)
        self.parent = line_parent_column(document, self.model)
        self.columns = line_columns(document, self.model)

    async def load(self, record_id: UUID) -> list[Any]:
        """Baris aktif dokumen, berurutan. Akses ke dokumennya sudah diperiksa pemanggil."""
        tenant_id = await ensure_tenant_bound(self.session)
        model = self.model
        stmt = (
            sa.select(model)
            .where(
                getattr(model, self.parent) == record_id,
                model.tenant_id == tenant_id,
                model.deleted_at.is_(None),
            )
            .order_by(model.position, model.id)
            .execution_options(populate_existing=True)
        )
        return list(await self.session.scalars(stmt))

    def draft(self, existing: Sequence[Any], items: Sequence[BaseModel] | None) -> LineSet:
        """Cocokkan `id` kiriman dengan baris dokumen ini (`existing`). `items` None = baris tetap
        (kait modul tetap menerima semuanya)."""

        def current(line: Any) -> dict[str, Any]:
            return {"id": line.id} | {c: getattr(line, c) for c in self.columns}

        if items is None:
            return LineSet([current(x) for x in existing], tuple(existing), (), reordered=False)
        if len(items) > self.spec.max:
            raise RecordLinesInvalid([LineIssue("record.lines_max")])
        unused = {line.id: line for line in existing}
        seen: set[UUID] = set()
        issues: list[LineIssue] = []
        rows: list[dict[str, Any]] = []
        sources: list[Any] = []
        for index, item in enumerate(items):
            values = item.model_dump()
            line_id = values.pop("id", None)
            source = None
            if line_id is not None:
                if line_id in seen:
                    issues.append(LineIssue("record.line_duplicate", index, "id"))
                else:
                    seen.add(line_id)
                    # Terhapus, milik dokumen lain, atau tak dikenal: satu galat yang sama.
                    if (source := unused.pop(line_id, None)) is None:
                        issues.append(LineIssue("record.line_unknown", index, "id"))
            base = current(source) if source is not None else {"id": None}
            rows.append(base | values)
            sources.append(source)
        if issues:
            raise RecordLinesInvalid(issues)
        return LineSet(rows, tuple(sources), tuple(unused.values()), reordered=True)

    async def check_references(self, lines: LineSet, company_id: UUID | None) -> None:
        """Rujukan baru atau berubah: satu query berkunci per kolom, aturan sama dengan kepala."""
        issues: list[LineIssue] = []
        for column, ui in self.spec.fields.items():
            if ui.ref is None:
                continue
            wanted = [
                (index, row[column])
                for index, (row, source) in enumerate(zip(lines.rows, lines.sources, strict=True))
                if row.get(column) is not None
                and (source is None or getattr(source, column) != row[column])
            ]
            if not wanted:
                continue
            repository = resources.require(ui.ref).repository(self.session)
            targets = await repository.referenced_many({value for _, value in wanted})
            issues += [
                LineIssue("record.reference_invalid", index, column)
                for index, value in wanted
                if value not in targets or company_of(targets[value], company_id) != company_id
            ]
        if issues:
            raise RecordLinesInvalid(sorted(issues, key=lambda i: i.row or 0))

    def writer(self, lines: LineSet) -> Callable[[BaseRecord], None]:
        """`attach` untuk repository: tanpa query, semua perubahan ikut flush dokumennya."""
        count = len(lines.sources)
        if len(lines.rows) != count:
            raise ValueError("line hooks must not add or remove rows")

        def write(record: BaseRecord) -> None:
            position = 0
            for row, source in zip(lines.rows, lines.sources, strict=True):
                values = {c: row[c] for c in self.columns if c in row}
                # `position` hanya perlu naik: baris lain tidak disentuh bila tidak perlu.
                old: int | None = None if source is None else source.position
                if old is not None and (not lines.reordered or old > position):
                    position = old
                else:
                    position += 1
                if source is None:
                    line = self.model(id=uuid7(), tenant_id=record.tenant_id, **values)
                    setattr(line, self.parent, record.id)
                    line.position = position
                    if "company_id" in sa.inspect(self.model).columns:
                        line.company_id = record.company_id  # type: ignore[attr-defined]
                    self.session.add(line)
                    continue
                for column, value in (values | {"position": position}).items():
                    if getattr(source, column) != value:
                        setattr(source, column, value)
            for line in lines.removed:
                mark_deleted(line, uuid7())  # batch sendiri: tidak ikut pulih bersama dokumennya

        return write

    async def read(self, record_id: UUID) -> list[BaseModel]:
        """Baris untuk jawaban detail; `<kolom>_label` rujukan = `kode — nama`."""
        records = await self.load(record_id)
        labels: dict[str, dict[UUID, str]] = {}
        for column, ui in self.spec.fields.items():
            if ui.ref is not None and f"{column}_label" in self.spec.read_schema.model_fields:
                ids = {getattr(r, column) for r in records}
                labels[column] = await reference_labels(self.session, ui.ref, ids, with_code=True)
        return [
            self.spec.read_schema.model_validate(record).model_copy(
                update={f"{c}_label": found.get(getattr(record, c)) for c, found in labels.items()}
            )
            for record in records
        ]
