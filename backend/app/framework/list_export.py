"""Ekspor tampilan list ke xlsx/csv (CORE-IMX-01/02, ADR 0015 bagian B).

Filter, pencarian, dan urutan memakai grammar list yang sama (`list_query`), jadi baris yang keluar
sama dengan yang boleh dilihat pemanggil di daftar. Kolom yang boleh diminta = field metadata yang
terbaca pemanggil (`read_perm`, tanpa kolom redaksi `exportable: false`) + field kustom
yang terlihat oleh role-nya.
Permintaan yang melebihi `MAX_EXPORT_ROWS`/`MAX_EXPORT_CELLS` ditolak, tidak dipotong diam-diam.

Beban (#273): ekspor berjalan di dalam `export_slot` (batas per pengguna, tenant, dan proses) dan
melepas koneksi DB selama berkas ditulis.
"""

import asyncio
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

import sqlalchemy as sa
from fastapi import Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import current_user_id, require_tenant_id
from app.framework.audit.recorder import recent_events, record_event
from app.framework.custom_fields.registry import customizable
from app.framework.custom_fields.service import CustomFieldService
from app.framework.custom_fields.visibility import FieldAudience, is_visible
from app.framework.errors import (
    ExportBusy,
    ExportRateLimited,
    ExportTooManyRows,
    InvalidListParam,
    ListFieldNotAllowed,
    PermissionDenied,
    ProblemError,
    preferred_language,
)
from app.framework.imx.export import CSV_MIME, XLSX_MIME, write_rows_csv, write_rows_xlsx
from app.framework.imx.spec import ALL_COLUMNS, ColumnSpec, SheetSpec
from app.framework.list_query import CUSTOM_PREFIX, ListParams, ListResult
from app.framework.ui_meta import build_meta, permission_code, ui_models

MAX_EXPORT_ROWS = 10_000
MAX_EXPORT_COLUMNS = 100
MAX_EXPORT_CELLS = 300_000  # xlsx ±10 µs/sel: paling lama beberapa detik CPU per berkas
MAX_CONCURRENT_EXPORTS = 3  # per proses
MAX_CONCURRENT_EXPORTS_PER_TENANT = 2  # selalu tersisa slot untuk tenant lain
EXPORTS_PER_MINUTE = 10  # per pengguna: percobaan di proses ini, dan berkas selesai dari audit
_WINDOW_SECONDS = 60.0
_COLUMN = re.compile(r"^(cf\.)?[a-z][a-z0-9_]{0,63}$")

# Nama field per model: {field: (id, en)}; disamakan dengan katalog web oleh test.
FieldLabels = Mapping[str, tuple[str, str]]


# Keadaan proses ini. Ekspor/impor yang berjalan: (tenant, pengguna); percobaan: waktu monotonic.
_running: set[tuple[UUID, UUID | None]] = set()
_attempts: dict[tuple[str, UUID], deque[float]] = {}


def _count_attempt(action: str, user_id: UUID, per_minute: int) -> bool:
    """Batas laju di memori: ikut menghitung permintaan yang akhirnya ditolak (mis. 422)."""
    now = time.monotonic()
    for key in [k for k, times in _attempts.items() if now - times[-1] >= _WINDOW_SECONDS]:
        del _attempts[key]
    times = _attempts.setdefault((action, user_id), deque())
    while times and now - times[0] >= _WINDOW_SECONDS:
        times.popleft()
    if len(times) >= per_minute:
        return False
    times.append(now)
    return True


@asynccontextmanager
async def file_slot(
    session: AsyncSession,
    action: Literal["export", "import"],
    *,
    per_minute: int,
    busy: type[ProblemError],
    limited: type[ProblemError],
) -> AsyncIterator[None]:
    """Jatah satu pekerjaan berkas (ekspor dan impor berbagi slot); 429 bila penuh. Menolak, bukan
    mengantre: permintaan yang menunggu tetap memegang koneksi DB dari pemeriksaan izinnya."""
    tenant_id, user_id = require_tenant_id(), current_user_id()
    if user_id is not None and not _count_attempt(action, user_id, per_minute):
        raise limited()
    own = sum(tenant == tenant_id for tenant, _ in _running)
    if (
        len(_running) >= MAX_CONCURRENT_EXPORTS
        or own >= MAX_CONCURRENT_EXPORTS_PER_TENANT
        or any(user == user_id for _, user in _running)  # satu akun, tenant mana pun
    ):
        raise busy()
    key = (tenant_id, user_id)
    _running.add(key)  # tanpa `await` sejak pemeriksaan, jadi tidak ada celah di event loop
    try:
        if user_id is not None:  # lintas instance: berkas yang selesai, dari audit
            recent = await recent_events(session, action, user_id, timedelta(minutes=1))
            if recent >= per_minute:
                raise limited()
        yield
    finally:
        _running.discard(key)


async def in_thread[T](work: Callable[[], T]) -> T:
    """Kerja berkas yang berat CPU: di thread agar event loop tetap melayani request lain."""
    task = asyncio.create_task(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})  # thread tak bisa dihentikan: slot ditahan sampai selesai
        raise


def export_slot(session: AsyncSession) -> AbstractAsyncContextManager[None]:
    return file_slot(
        session,
        "export",
        per_minute=EXPORTS_PER_MINUTE,
        busy=ExportBusy,
        limited=ExportRateLimited,
    )


class ExportAccess(FieldAudience, Protocol):
    """Subset `AccessContext` yang dibutuhkan ekspor."""

    @property
    def permissions(self) -> frozenset[str]: ...

    @property
    def company_id(self) -> UUID | None: ...


@dataclass(frozen=True, slots=True)
class ExportParams:
    format: Literal["xlsx", "csv"] = "xlsx"
    columns: tuple[str, ...] = ()  # kosong = kolom default daftar
    lang: str = "id"


def export_params(
    request: Request,
    format: Annotated[Literal["xlsx", "csv"], Query()] = "xlsx",
    columns: Annotated[
        str | None,
        Query(max_length=4000, description="Mis. `code,legal_name,cf.region`; urutan dipakai."),
    ] = None,
) -> ExportParams:
    keys: tuple[str, ...] = ()
    if columns is not None and columns.strip():
        keys = tuple(k.strip() for k in columns.split(","))
        if len(keys) > MAX_EXPORT_COLUMNS or len(set(keys)) != len(keys):
            raise InvalidListParam("columns")
        if any(_COLUMN.fullmatch(k) is None for k in keys):
            raise InvalidListParam("columns")
    lang = preferred_language(request.headers.get("accept-language"))
    return ExportParams(format=format, columns=keys, lang=lang)


@dataclass(frozen=True, slots=True)
class ExportPlan:
    """Hasil pemeriksaan izin & kolom; `params` dipakai pemanggil untuk memuat baris."""

    model_key: str
    table: str
    params: ListParams
    sheet: SheetSpec
    numeric: frozenset[str]
    export: ExportParams
    active_company: UUID | None = None  # `X-Company-Id`
    filter_company: UUID | None = None  # dari query: belum tentu ada atau dalam scope


async def plan_export(
    session: AsyncSession,
    access: ExportAccess,
    model_key: str,
    params: ListParams,
    export: ExportParams,
    labels: FieldLabels,
    *,
    company_id: UUID | None = None,
) -> ExportPlan:
    """Izin `export` diperiksa route; di sini `view` (isi berkas = isi daftar) dan kolom.

    `company_id` = filter company daftar; bila ada, field kustom memakai definisi company itu."""
    ui, model = ui_models()[model_key]
    if permission_code(ui, "view") not in access.permissions:
        raise PermissionDenied()
    pick = 1 if export.lang == "en" else 0
    columns: dict[str, str] = {}
    default: list[str] = []
    numeric: set[str] = set()
    for field in build_meta(model_key, access.permissions)["fields"]:
        key = field["key"]
        if field.get("exportable") is False:
            continue
        columns[key] = labels[key][pick]
        if field["listDefault"]:
            default.append(key)
    if any(k.startswith(CUSTOM_PREFIX) for k in export.columns) and customizable.is_registered(
        model_key
    ):
        specs = await CustomFieldService(session).effective_fields(
            model_key, company_id or access.company_id
        )
        for spec in specs.values():
            if spec.field_type == "file" or not is_visible(spec, access):
                continue
            key = f"{CUSTOM_PREFIX}{spec.key}"
            label_id = spec.label.get("id", spec.key)
            columns[key] = (spec.label.get("en") or label_id) if pick else label_id
            if spec.field_type in ("integer", "decimal", "money"):
                numeric.add(key)
    # Kolom terlarang dan tak dikenal sengaja identik (422), seperti sort/filter.
    if any(k not in columns for k in export.columns):
        raise ListFieldNotAllowed("columns")
    chosen = export.columns or tuple(default)
    row_limit = min(MAX_EXPORT_ROWS, MAX_EXPORT_CELLS // max(1, len(chosen)))
    return ExportPlan(
        model_key=model_key,
        table=str(sa.inspect(model).local_table.name),
        params=replace(params, page=1, page_size=row_limit, group_by=None),
        sheet=SheetSpec(model_key, tuple(ColumnSpec(k, columns[k]) for k in chosen)),
        numeric=frozenset(numeric),
        export=export,
        active_company=access.company_id,
        filter_company=company_id,
    )


def complete_rows[T](result: ListResult[T]) -> Sequence[T]:
    """Baris hasil `plan.params`; 422 bila melebihi batas (ditolak, tidak dipotong diam-diam)."""
    if result.has_more:
        raise ExportTooManyRows()
    return result.items


def _cell(value: Any, *, numeric: bool) -> Any:
    if isinstance(value, datetime):  # Excel tak mengenal zona waktu → teks ISO UTC, tak ambigu
        return (value.astimezone(UTC) if value.tzinfo else value).isoformat(timespec="seconds")
    if isinstance(value, list | tuple | set | frozenset):
        return ", ".join(str(v) for v in value)
    if isinstance(value, Mapping):  # uang field kustom: {"amount": "10.00", "currency": "IDR"}
        return f"{value.get('currency', '')} {value.get('amount', '')}".strip()
    if numeric and isinstance(value, str):  # desimal field kustom tersimpan sebagai teks
        try:
            return Decimal(value)
        except InvalidOperation:
            return value
    if value is None or isinstance(value, bool | int | Decimal | date | str):
        return value
    return str(value)


async def render_export(
    session: AsyncSession,
    plan: ExportPlan,
    rows: Sequence[Mapping[str, Any]],
) -> Response:
    """Tulis berkas & event audit `export` (tanpa nilai filter); pemanggil yang commit.

    `rows` berasal dari `complete_rows`. Transaksi baca ditutup dulu, jadi koneksi kembali ke pool
    selama berkas ditulis; event audit memakai transaksi baru. Dipanggil di dalam `export_slot`."""
    keys = [c.key for c in plan.sheet.columns]
    cells = [{k: _cell(r.get(k), numeric=k in plan.numeric) for k in keys} for r in rows]
    xlsx = plan.export.format == "xlsx"
    writer = write_rows_xlsx if xlsx else write_rows_csv
    await session.commit()  # hanya baca sampai di sini
    content = await in_thread(partial(writer, plan.sheet, cells, allowed=ALL_COLUMNS))
    await record_event(
        session,
        "export",
        entity_type=plan.table,
        # Filter query baru terbukti sah bila ada barisnya; jangan mencatat id sembarang.
        company_id=plan.active_company or (plan.filter_company if rows else None),
        details={
            "format": plan.export.format,
            "rows": len(rows),
            "columns": keys,
            "filters": sorted({t.field for t in plan.params.filters}),
            "search": plan.params.q is not None,
        },
    )
    name = f"{plan.model_key.replace('.', '-')}-{datetime.now(UTC):%Y%m%d}.{plan.export.format}"
    return Response(
        content,
        media_type=XLSX_MIME if xlsx else CSV_MIME,
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


EXPORT_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "Berkas ekspor",
        "content": {XLSX_MIME: {}, "text/csv": {}},
    }
}
