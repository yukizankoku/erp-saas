"""Baris dokumen yang disimpan bersama dokumennya (ADR 0024).

`lines` dari klien = keadaan akhir lengkap: `id` yang cocok diperbarui (hanya kolom yang berbeda),
tanpa `id` = baris baru, baris lama yang tidak disebut = soft delete. Urutan array = urutan baris.
Penguncian, status persetujuan/terposting, dan versi dokumen dijaga `framework.documents`.
Kelas ini berdiri sendiri: dipakai `ResourceService`, dan boleh dipakai service tulisan tangan.

Urutan pemakaian: `load` → `draft` → `check_references` → isi kolom `computed` pada `rows` →
`writer` sebagai `attach` di `TenantRepository.create/update`.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, localcontext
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


def quantized(model: type[BaseRecord], values: Mapping[str, Any]) -> dict[str, Any]:
    """Decimal dibulatkan ke skala kolom `Numeric`-nya seperti PostgreSQL (setengah menjauhi nol).
    Tanpa ini hasil hitungan (mis. qty/3) selalu tampak berubah dari nilai tersimpan."""
    columns = sa.inspect(model).columns
    result = dict(values)
    with localcontext(prec=100):
        for key, value in values.items():
            if not isinstance(value, Decimal) or not value.is_finite() or key not in columns:
                continue
            if value.adjusted() > 60:  # di luar presisi `quantize`; ditolak `out_of_range`
                continue
            if (scale := getattr(columns[key].type, "scale", None)) is not None:
                result[key] = value.quantize(Decimal(1).scaleb(-scale), ROUND_HALF_UP)
    return result


def out_of_range(model: type[BaseRecord], values: Mapping[str, Any]) -> list[str]:
    """Kolom yang nilainya (sesudah `quantized`) tidak muat di database. Input sudah dibatasi
    schema; ini untuk hasil hitungan kait server, supaya menjadi 422, bukan galat database."""
    columns = sa.inspect(model).columns
    found = []
    for key, value in values.items():
        if key not in columns or value is None:
            continue
        kind = columns[key].type
        exact = isinstance(kind, sa.Numeric) and not isinstance(kind, sa.Float)
        if not (exact or type(kind) is sa.Integer):
            continue
        if isinstance(value, float):  # kesalahan program: uang dan jumlah tanpa float
            raise ValueError(f"{model.__name__}.{key}: use Decimal or int, not float")
        if not isinstance(value, Decimal | int):
            continue
        number = Decimal(value)
        if not exact:
            if not number.is_finite() or not -(2**31) <= number < 2**31:
                found.append(key)
        elif (precision := getattr(kind, "precision", None)) is not None:
            digits = precision - (getattr(kind, "scale", None) or 0)
            if not number.is_finite() or (number and number.adjusted() >= digits):
                found.append(key)
    return found


@dataclass(frozen=True, slots=True)
class LineSet:
    """Keadaan akhir yang akan disimpan. `rows[i]` sejajar dengan `sources[i]` (None = baru)."""

    rows: list[dict[str, Any]]
    sources: tuple[Any, ...]
    removed: tuple[Any, ...]
    reordered: bool  # False = klien tidak mengirim `lines`: urutan tidak disentuh
    fixed: tuple[dict[str, Any], ...] = field(default=())  # `id` dan rujukan: kait tak boleh ubah
    order: tuple[dict[str, Any], ...] = field(default=())  # objek `rows` semula


class DocumentLines:
    def __init__(self, session: AsyncSession, document: type[BaseRecord], spec: LinesUI) -> None:
        self.session, self.spec = session, spec
        self.model: Any = line_model(spec)
        self.parent = line_parent_column(document, self.model)
        self.columns = line_columns(document, self.model)
        self.fixed = ("id", *(c for c, ui in spec.fields.items() if ui.ref is not None))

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

    def _line_set(
        self,
        rows: list[dict[str, Any]],
        sources: Sequence[Any],
        removed: Sequence[Any] = (),
        *,
        reordered: bool,
    ) -> LineSet:
        fixed = tuple({c: row.get(c) for c in self.fixed} for row in rows)
        return LineSet(rows, tuple(sources), tuple(removed), reordered, fixed, tuple(rows))

    def draft(self, existing: Sequence[Any], items: Sequence[BaseModel] | None) -> LineSet:
        """Cocokkan `id` kiriman dengan baris dokumen ini (`existing`). `items` None = baris tetap
        (kait modul tetap menerima semuanya)."""

        # Nilai hitungan lama tidak diteruskan: kait wajib mengisinya lagi (`writer` memeriksa).
        kept = [c for c in self.columns if c not in self.spec.computed]

        def current(line: Any) -> dict[str, Any]:
            return {"id": line.id} | {c: getattr(line, c) for c in kept}

        if items is None:
            return self._line_set([current(x) for x in existing], existing, reordered=False)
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
            rows.append(base | quantized(self.model, values))
            sources.append(source)
        if issues:
            raise RecordLinesInvalid(issues)
        return self._line_set(rows, sources, tuple(unused.values()), reordered=True)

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
        """`attach` untuk repository: tanpa query, semua perubahan ikut flush dokumennya.
        `rows` yang ditambah, dibuang, diurutkan, atau diubah rujukannya sejak `draft` = galat
        program: isinya bisa tertukar, atau rujukannya lolos tanpa pemeriksaan."""
        if len(lines.rows) != len(lines.sources):
            raise ValueError("line hooks must not add or remove rows")
        # Identitas objek: dua baris baru tanpa beda rujukan pun tidak boleh ditukar.
        moved = any(a is not b for a, b in zip(lines.rows, lines.order, strict=True))
        if moved or [{c: row.get(c) for c in self.fixed} for row in lines.rows] != list(
            lines.fixed
        ):
            raise ValueError("line hooks must not reorder rows or change ids and references")
        if unset := [c for c in self.spec.computed if any(r.get(c) is None for r in lines.rows)]:
            raise ValueError(f"line hooks must set computed columns: {unset}")

        def write(record: BaseRecord) -> None:
            position = 0
            for row, source in zip(lines.rows, lines.sources, strict=True):
                values = quantized(self.model, {c: row[c] for c in self.columns if c in row})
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
