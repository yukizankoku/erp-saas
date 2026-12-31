"""Impor xlsx/csv ke daftar (CORE-IMX-03..07, ADR 0015 bagian B2).

Tanpa penyimpanan berkas: klien mengirim berkas yang sama untuk simulasi lalu eksekusi. Keduanya
menulis lewat service modul yang sama (izin, scope, kuota, field kustom, audit); simulasi dan impor
yang ditolak diakhiri ROLLBACK, jadi simulasi menemukan galat yang sama dan tidak mengubah data.

Kolom = field metadata yang boleh ditulis pemanggil + field kustom yang boleh ia ubah.
"""

import asyncio
import logging
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from typing import Annotated, Any, Literal, Protocol

import sqlalchemy as sa
from fastapi import Query, Request, Response
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.plans.service import EntitlementService
from app.framework.audit.context import audit_context
from app.framework.audit.recorder import record_event
from app.framework.custom_fields.errors import ITEM_CODES, CustomFieldsInvalid
from app.framework.custom_fields.field_types import FieldSpec
from app.framework.custom_fields.registry import customizable
from app.framework.custom_fields.service import CustomFieldService
from app.framework.custom_fields.visibility import is_editable
from app.framework.errors import (
    ImportBusy,
    ImportRateLimited,
    ImxError,
    InvalidListParam,
    PermissionDenied,
    PlanLimitExceeded,
    ProblemError,
    RecordFieldInvalid,
    error_message,
    preferred_language,
)
from app.framework.imx.export import XLSX_MIME, write_errors_xlsx
from app.framework.imx.importer import ImportMode, ImportOutcome, RowIssue, Stopped, run_import
from app.framework.imx.reader import ParsedFile, ReaderLimits, cell_to_text, parse_upload
from app.framework.imx.spec import ALL_COLUMNS, ColumnSpec, ColumnType, SheetSpec
from app.framework.imx.template import build_template
from app.framework.imx.validate import (
    HeaderMapping,
    RowResult,
    map_headers,
    norm_header,
    validate_rows,
)
from app.framework.list_export import ExportAccess, file_slot, in_thread
from app.framework.list_query import CUSTOM_PREFIX
from app.framework.plan_quota import prepare_quota_lock
from app.framework.resource_registry import FieldLabels
from app.framework.ui_meta import build_meta, permission_code, ui_models

MAX_IMPORT_BYTES = 4 * 1024 * 1024  # di bawah batas body serverless (4,5 MB)
MAX_IMPORT_ROWS = 10_000  # batas teknis; paket bisa lebih kecil (`import_max_rows`)
MAX_IMPORT_COLUMNS = 100
MAX_SAVE_FAILURES = 200  # baris yang gagal di DB; setelah itu impor dihentikan
APPLY_SECONDS = 18.0  # `maxDuration` fungsi 30 detik, termasuk mengurai berkas dan COMMIT
UPLOAD_SECONDS = 10.0  # slot berkas dipegang selama menerima body; ditambah di atas < 30 detik
IMPORTS_PER_MINUTE = 20  # satu impor lazimnya 3-4 permintaan (simulasi, ubah pemetaan, eksekusi)
MAX_ISSUES = 200  # temuan di JSON; selengkapnya di berkas galat
MAX_TOTAL_ISSUES = 20_000  # setelah itu impor dihentikan
_SAMPLE_ROWS = 5
_SAMPLE_CHARS = 80
_LIMITS = ReaderLimits(
    max_file_bytes=MAX_IMPORT_BYTES,
    max_uncompressed_bytes=30 * 1024 * 1024,
    max_columns=MAX_IMPORT_COLUMNS,
)
logger = logging.getLogger(__name__)


class ImportAccess(ExportAccess, Protocol):
    """Subset `AccessContext` yang dibutuhkan impor."""


class ImportAdapter(Protocol):
    """Bagian per model, dimiliki modulnya. Satu instance per permintaan."""

    model_key: str
    labels: FieldLabels
    examples: Mapping[str, str]
    keys: tuple[str, ...]  # kolom pencocok create-vs-update
    defaults: Mapping[str, Any]  # nilai bila sel kosong, mis. company aktif

    async def prepare(self, texts: Mapping[str, Collection[str]]) -> None:
        """Muat sekaligus data rujukan & record yang disebut berkas (teks unik per kolom), hanya
        yang boleh dilihat pemanggil."""

    def resolve(self, column: str, text: str, values: Mapping[str, Any]) -> Sequence[Any]: ...

    def exists(self, keys: Mapping[str, Any]) -> bool: ...

    async def create(self, values: dict[str, Any], custom: dict[str, Any]) -> None: ...

    async def update(self, values: dict[str, Any], custom: dict[str, Any]) -> None:
        """`values` hanya kolom yang terisi di berkas, termasuk kolom kunci."""


@dataclass(frozen=True, slots=True)
class ImportParams:
    dry_run: bool = True
    mode: ImportMode = "all_or_nothing"
    mapping: Mapping[int, str] | None = None  # nomor kolom berkas (0 = pertama) → kunci
    error_file: bool = False
    lang: str = "id"


class ImportColumn(BaseModel):
    key: str
    label: str
    required: bool
    index: int | None  # kolom berkas yang dipakai; None = tidak dipetakan


class ImportIssue(BaseModel):
    row: int
    column: str | None
    code: str
    msg: str


class ImportReport(BaseModel):
    """`created`/`updated` pada simulasi = yang akan dibuat/diperbarui. `applied` = tersimpan."""

    dry_run: bool
    mode: ImportMode
    applied: bool
    total: int
    created: int
    updated: int
    failed: int
    # `errors`/`time`: dihentikan di tengah (terlalu banyak galat / terlalu lama), tak ada tersimpan
    stopped: Stopped | None
    header: list[str]
    columns: list[ImportColumn]
    missing: list[str]  # kolom kunci yang belum dipetakan: baris belum diperiksa
    sample: list[list[str | None]]  # beberapa baris pertama, seurutan `header`
    issues: list[ImportIssue]
    issues_truncated: bool


def import_params(
    request: Request,
    dry_run: Annotated[bool, Query(description="Simulasi: periksa tanpa menyimpan.")] = True,
    mode: Annotated[ImportMode, Query()] = "all_or_nothing",
    map: Annotated[
        list[str] | None,
        Query(
            max_length=MAX_IMPORT_COLUMNS,
            description="`<nomor kolom>:<kunci>`, mis. `0:code`; bawaan: cocokkan judul.",
        ),
    ] = None,
    result: Annotated[
        Literal["report", "error_file"],
        Query(description="`error_file` = berkas xlsx berisi semua galat (hanya simulasi)."),
    ] = "report",
) -> ImportParams:
    mapping: dict[int, str] | None = None
    if map is not None:
        mapping = {}
        for item in map:
            index, _, key = item.partition(":")
            if not (index.isascii() and index.isdigit() and len(index) <= 3 and key):
                raise InvalidListParam("map")
            if int(index) in mapping or key in mapping.values():
                raise InvalidListParam("map")
            mapping[int(index)] = key
    if result == "error_file" and not dry_run:
        raise InvalidListParam("result")
    return ImportParams(
        dry_run=dry_run,
        mode=mode,
        mapping=mapping,
        error_file=result == "error_file",
        lang=preferred_language(request.headers.get("accept-language")),
    )


# ------------------------------------------------------------------ kolom


@dataclass(frozen=True, slots=True)
class _Plan:
    sheet: SheetSpec
    custom: Mapping[str, FieldSpec]  # `cf.<key>` → definisi
    aliases: Mapping[str, str]  # label bahasa lain → kunci


_META_TYPES: dict[str, ColumnType] = {
    "text": "text",
    "number": "int",
    "money": "decimal",
    "date": "date",
    "select": "choice",
    "boolean": "bool",
    "reference": "ref",
}
_CUSTOM_TYPES: dict[str, ColumnType] = {
    "text": "text",
    "integer": "int",
    "decimal": "decimal",
    "date": "date",
    "boolean": "bool",
    "datetime": "text",
    "choice": "text",
    "multi_choice": "text",
    "money": "text",
}  # `relation` dan `file` belum bisa diimpor
_NOTES = {
    "id": {
        "max": "Maks. {n} karakter.",
        "datetime": "Waktu ISO dengan zona, mis. 2026-12-28T09:00+07:00.",
        "multi_choice": "Pisahkan dengan koma.",
        "money": "Mis. IDR 15000.00.",
        "options": "Pilihan: {options}.",
    },
    "en": {
        "max": "Max. {n} characters.",
        "datetime": "ISO time with zone, e.g. 2026-12-28T09:00+07:00.",
        "multi_choice": "Separate with commas.",
        "money": "E.g. IDR 15000.00.",
        "options": "Options: {options}.",
    },
}


async def _plan(
    session: AsyncSession, access: ImportAccess, adapter: ImportAdapter, lang: str
) -> _Plan:
    _, model = ui_models()[adapter.model_key]
    pick = 1 if lang == "en" else 0
    note = _NOTES[lang]
    columns: list[ColumnSpec] = []
    aliases: dict[str, str] = {}
    for meta in build_meta(adapter.model_key, access.permissions)["fields"]:
        key = meta["key"]
        kind = _META_TYPES.get(meta["type"])
        if meta["readOnly"] or kind is None:
            continue
        column_type = sa.inspect(model).columns[key].type
        if kind == "int" and not isinstance(column_type, sa.Integer):
            kind = "decimal"
        columns.append(
            ColumnSpec(
                key,
                adapter.labels[key][pick],
                kind,
                # Kunci pencocok wajib ada, juga bila form boleh mengosongkannya (nomor otomatis).
                required=(meta["required"] or key in adapter.keys) and key not in adapter.defaults,
                choices=tuple(o["value"] for o in meta.get("options", ())),
                example=adapter.examples.get(key),
                help=note["max"].format(n=meta["maxLength"]) if "maxLength" in meta else None,
            )
        )
        aliases[adapter.labels[key][1 - pick]] = key
    # Label field kustom tidak boleh mengambil judul kolom sistem, dalam bahasa mana pun.
    system = {norm_header(n) for c in columns for n in (c.key, *adapter.labels[c.key])}
    custom: dict[str, FieldSpec] = {}
    if customizable.is_registered(adapter.model_key):
        specs = await CustomFieldService(session).effective_fields(
            adapter.model_key, access.company_id
        )
        for spec in specs.values():
            if spec.field_type not in _CUSTOM_TYPES or not is_editable(spec, access):
                continue
            key = f"{CUSTOM_PREFIX}{spec.key}"
            custom[key] = spec
            names = (spec.label.get("id", spec.key), spec.label.get("en"))
            hints = [note[spec.field_type]] if spec.field_type in note else []
            if options := spec.config.get("options"):
                hints.append(note["options"].format(options=", ".join(o["value"] for o in options)))
            columns.append(
                ColumnSpec(
                    key,
                    (names[1] if pick else None) or names[0],
                    _CUSTOM_TYPES[spec.field_type],
                    required=spec.required and spec.default_value is None,
                    help=" ".join(hints) or None,
                )
            )
            other = names[0] if pick else names[1]
            if other and norm_header(other) not in system:
                aliases[other] = key
    # Alias tidak boleh mengalahkan kunci atau label kolom lain (`map_headers`: alias lebih dulu).
    taken = {norm_header(name) for c in columns for name in (c.label, c.key)}
    return _Plan(
        SheetSpec(adapter.model_key, tuple(columns), adapter.keys),
        custom,
        {label: key for label, key in aliases.items() if norm_header(label) not in taken},
    )


def _custom_value(spec: FieldSpec, value: Any) -> Any:
    """Nilai sel → bentuk yang divalidasi `normalize_value` (salah bentuk = galat di sana)."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    if spec.field_type == "multi_choice":
        return [part.strip() for part in value.split(",") if part.strip()]
    if spec.field_type == "money":  # "IDR 15000.00", "15000.00 IDR", atau "15000.00"
        parts = value.split()
        amounts = [p for p in parts if p[-1].isdigit()]
        codes = [p.upper() for p in parts if not p[-1].isdigit()]
        if len(amounts) != 1 or len(codes) > 1:
            return value
        return {"amount": amounts[0]} | ({"currency": codes[0]} if codes else {})
    return value


# ------------------------------------------------------------------ galat

_PYDANTIC_CODES = {
    "missing": "required",
    "string_too_short": "min_length",
    "string_too_long": "max_length",
    "greater_than_equal": "min",
    "greater_than": "min",
    "less_than_equal": "max",
    "literal_error": "choice",
}


def _issues(row: int, exc: ProblemError | ValidationError) -> list[RowIssue]:
    if isinstance(exc, ValidationError):
        return [
            RowIssue(
                row,
                str(e["loc"][0]) if e["loc"] else None,
                _PYDANTIC_CODES.get(e["type"], "invalid"),
            )
            for e in exc.errors(include_input=False, include_url=False)
        ]
    if isinstance(exc, CustomFieldsInvalid):
        return [
            RowIssue(row, f"{CUSTOM_PREFIX}{i.key}" if i.key else None, i.code) for i in exc.issues
        ]
    if isinstance(exc, RecordFieldInvalid):
        return [RowIssue(row, exc.field, exc.reason)]
    return [RowIssue(row, None, exc.code)]


def _message(code: str, lang: str) -> str:
    if "." in code:
        return error_message(code, lang)
    prefix = "custom_field.item." if code in ITEM_CODES else "import.item."
    return error_message(f"{prefix}{code}", lang)


# ------------------------------------------------------------------ alur


async def _read_body(request: Request) -> bytes:
    """Body mentah (bukan multipart), dihentikan begitu melewati batas."""
    data = bytearray()
    try:
        async with asyncio.timeout(UPLOAD_SECONDS):
            async for chunk in request.stream():
                data += chunk
                if len(data) > MAX_IMPORT_BYTES:
                    raise ImxError("imx.file_too_large", 413)
    except TimeoutError as exc:
        raise ImxError("imx.upload_timeout", 408) from exc
    if not data:
        raise ImxError("imx.invalid_file")
    return bytes(data)


async def _parse(data: bytes, max_rows: int) -> ParsedFile:
    try:
        limits = replace(_LIMITS, max_rows=max_rows)
        return await in_thread(partial(parse_upload, data, limits=limits))
    except ImxError as exc:
        if exc.code == "imx.too_many_rows":
            exc.details = {"limit": max_rows}
        raise


def _mapping(plan: _Plan, parsed: ParsedFile, params: ImportParams) -> HeaderMapping:
    if params.mapping is None:
        return map_headers(plan.sheet, parsed.header, plan.aliases, allowed=ALL_COLUMNS)
    known = {c.key for c in plan.sheet.columns}  # sudah tersaring izin tulis
    if any(k not in known or i >= len(parsed.header) for i, k in params.mapping.items()):
        raise InvalidListParam("map")
    return HeaderMapping({k: i for i, k in params.mapping.items()}, [], [])


def _texts(
    parsed: ParsedFile, mapping: HeaderMapping, keys: Collection[str]
) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for key in keys:
        index = mapping.index_by_key.get(key)
        cells = () if index is None else (r[index] for _, r in parsed.rows if index < len(r))
        out[key] = {text for cell in cells if (text := cell_to_text(cell)) is not None}
    return out


async def _run(
    session: AsyncSession,
    access: ImportAccess,
    adapter: ImportAdapter,
    plan: _Plan,
    parsed: ParsedFile,
    mapping: HeaderMapping,
    deadline: float,
) -> ImportOutcome:
    await prepare_quota_lock(session, "import")  # tunggu kunci baris/kuota maks. 3 detik → 409
    refs = [c.key for c in plan.sheet.columns if c.type == "ref"]
    await adapter.prepare(_texts(parsed, mapping, {*refs, *plan.sheet.import_keys}))
    rows = await in_thread(
        partial(
            validate_rows,
            plan.sheet,
            parsed,
            mapping,
            resolver=lambda col, text, values: adapter.resolve(col.key, text, values),
            exists=adapter.exists,
            defaults=adapter.defaults,
        )
    )
    ui, _ = ui_models()[adapter.model_key]
    can = {
        action: permission_code(ui, code) in access.permissions
        for action, code in (("create", "create"), ("update", "edit"))
    }
    full: list[RowIssue] = []  # kuota habis: baris baru berikutnya ditolak tanpa menyentuh DB

    async def save(row: RowResult) -> list[RowIssue]:
        assert row.values is not None and row.action is not None
        if not can[row.action]:
            return [RowIssue(row.row_number, None, PermissionDenied.code)]
        if row.action == "create" and full:
            return [replace(full[0], row=row.row_number)]
        custom = {
            k.removeprefix(CUSTOM_PREFIX): _custom_value(plan.custom[k], v)
            for k, v in row.values.items()
            if k in plan.custom
        }
        values = {k: v for k, v in row.values.items() if k not in plan.custom}
        apply = adapter.create if row.action == "create" else adapter.update
        try:
            async with session.begin_nested():  # baris gagal tidak meninggalkan tulisan
                await apply(values, custom)
        except (ProblemError, ValidationError) as exc:
            issues = _issues(row.row_number, exc)
            if isinstance(exc, PlanLimitExceeded):
                full.extend(issues)
            return issues
        return []

    with audit_context(source="import"):
        return await run_import(
            rows,
            save,
            max_save_failures=MAX_SAVE_FAILURES,
            max_issues=MAX_TOTAL_ISSUES,
            deadline=deadline,
        )


async def import_file(
    session: AsyncSession,
    access: ImportAccess,
    adapter: ImportAdapter,
    request: Request,
    params: ImportParams,
) -> ImportReport | Response:
    """Jalankan impor. Tidak commit: bila `applied`, pemanggil yang commit; selain itu transaksi
    sudah di-ROLLBACK. Izin `import` diperiksa route; di sini `view` (tahu record sudah ada) dan
    per baris `create`/`edit`."""
    ui, model = ui_models()[adapter.model_key]
    if permission_code(ui, "view") not in access.permissions:
        raise PermissionDenied()
    async with file_slot(
        session,
        "import",
        per_minute=IMPORTS_PER_MINUTE,
        busy=ImportBusy,
        limited=ImportRateLimited,
    ):
        plan = await _plan(session, access, adapter, params.lang)
        plan_rows = await EntitlementService(session).limit("import_max_rows")
        max_rows = MAX_IMPORT_ROWS if plan_rows is None else min(MAX_IMPORT_ROWS, plan_rows)
        await session.commit()  # hanya baca: koneksi dilepas selama berkas diterima & diurai
        data = await _read_body(request)
        started = time.monotonic()
        parsed = await _parse(data, max_rows)
        del data
        mapping = _mapping(plan, parsed, params)
        missing = [
            k
            for k in plan.sheet.import_keys
            if k not in mapping.index_by_key and k not in adapter.defaults
        ]
        outcome = ImportOutcome(total=len(parsed.rows))
        applied = False
        if not missing:
            outcome = await _run(
                session, access, adapter, plan, parsed, mapping, started + APPLY_SECONDS
            )
            applied = not params.dry_run and outcome.accepted(params.mode)
            if applied:
                await record_event(
                    session,
                    "import",
                    entity_type=str(sa.inspect(model).local_table.name),
                    company_id=access.company_id,
                    details={
                        "rows": outcome.total,
                        "created": outcome.created,
                        "updated": outcome.updated,
                        "failed": outcome.failed,
                        "mode": params.mode,
                        "columns": sorted(mapping.index_by_key),
                    },
                )
            else:
                await session.rollback()
                logger.info(  # simulasi tidak diaudit; jumlah saja, tanpa isi berkas
                    "import checked: model=%s rows=%d failed=%d dry_run=%s",
                    adapter.model_key,
                    outcome.total,
                    outcome.failed,
                    params.dry_run,
                )
        labels = {c.key: c.label for c in plan.sheet.columns}
        if params.error_file:
            return await _error_file(adapter.model_key, outcome, labels, params.lang)
        return _report(params, plan, parsed, mapping, missing, outcome, applied)


def _report(
    params: ImportParams,
    plan: _Plan,
    parsed: ParsedFile,
    mapping: HeaderMapping,
    missing: list[str],
    outcome: ImportOutcome,
    applied: bool,
) -> ImportReport:
    width = len(parsed.header)

    def sample(raw: Sequence[Any]) -> list[str | None]:
        cells = [cell_to_text(v) for v in raw[:width]]
        cells += [None] * (width - len(cells))
        return [None if c is None else c[:_SAMPLE_CHARS] for c in cells]

    return ImportReport(
        dry_run=params.dry_run,
        mode=params.mode,
        applied=applied,
        total=outcome.total,
        created=outcome.created,
        updated=outcome.updated,
        failed=outcome.failed,
        stopped=outcome.stopped,
        header=[h[:_SAMPLE_CHARS] for h in parsed.header],
        columns=[
            ImportColumn(
                key=c.key,
                label=c.label,
                required=c.required or c.key in missing,
                index=mapping.index_by_key.get(c.key),
            )
            for c in plan.sheet.columns
        ],
        missing=missing,
        sample=[sample(raw) for _, raw in parsed.rows[:_SAMPLE_ROWS]],
        issues=[
            ImportIssue(row=i.row, column=i.column, code=i.code, msg=_message(i.code, params.lang))
            for i in outcome.issues[:MAX_ISSUES]
        ],
        issues_truncated=len(outcome.issues) > MAX_ISSUES,
    )


def _file(content: bytes, name: str) -> Response:
    return Response(
        content,
        media_type=XLSX_MIME,
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _error_file(
    model_key: str, outcome: ImportOutcome, labels: Mapping[str, str], lang: str
) -> Response:
    rows = [
        (i.row, "" if i.column is None else labels.get(i.column, i.column), _message(i.code, lang))
        for i in outcome.issues
    ]
    content = await in_thread(partial(write_errors_xlsx, rows, lang))
    return _file(content, f"{model_key.replace('.', '-')}-errors-{datetime.now(UTC):%Y%m%d}.xlsx")


async def import_template(
    session: AsyncSession, access: ImportAccess, adapter: ImportAdapter, request: Request
) -> Response:
    """Template xlsx sesuai kolom yang boleh diisi pemanggil (CORE-IMX-03)."""
    lang = preferred_language(request.headers.get("accept-language"))
    plan = await _plan(session, access, adapter, lang)
    content = await in_thread(partial(build_template, plan.sheet, lang))
    return _file(content, f"{adapter.model_key.replace('.', '-')}-template.xlsx")


TEMPLATE_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"description": "Template xlsx", "content": {XLSX_MIME: {}}}
}
# Body mentah tidak dikenali FastAPI: dideklarasikan sendiri agar masuk OpenAPI.
IMPORT_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    }
}
IMPORT_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"description": "Laporan impor, atau berkas galat", "content": {XLSX_MIME: {}}}
}
