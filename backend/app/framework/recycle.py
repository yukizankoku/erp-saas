"""Soft delete berantai, Recycle Bin, restore & purge (PRD §7.7 CORE-REC-01..06; ADR 0013).

Deklarasi model (semua opsional, atribut kelas):

- `__recycle_children__ = ("tabel_anak", ...)`: anak yang ikut terhapus/pulih bersama induk
  (nama tabel; kolom FK dicari dari `tenant_fk` anak ke tabel induk). Anak yang terhapus oleh
  satu `soft_delete` memakai `delete_batch_id` yang sama; restore induk memulihkan anak dari batch
  itu saja (anak yang dihapus lebih dulu/terpisah tetap di Recycle Bin).
- `__posted_statuses__ = frozenset({"posted"})` (+ `__posted_column__`, default `status`) atau
  metode `is_posted()`: record terposting tak boleh dihapus (`record.posted_locked`, 422).
- `__purge_exempt__ = True`: dikecualikan dari purge (retensi legal, mis. dokumen keuangan/pajak).
- `__recycle_search__ = ("code", "name")`: kolom teks yang dicari filter `query` (ILIKE).
- `__recycle_module__`: kunci modul untuk filter per-modul (default: dari `app.modules.<m>`).

Service tidak commit (transaksi milik pemanggil). Restore/purge satu record memakai savepoint:
bila gagal (unique bentrok, induk terhapus, FK) seluruh perubahan record itu dibatalkan. Purge =
DELETE fisik lewat ORM (`session.delete`) → baris audit `purge` (listener `after_flush`).
"""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from app.core.ports.jobs import JobQueue, job_handlers
from app.core.tenancy.context import current_user_id, get_context, require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.audit.recorder import PURGE_INFO_KEY
from app.framework.errors import (
    ProblemError,
    PurgeBlocked,
    PurgeExempt,
    PurgeUnsupported,
    RecordNotFound,
    RecordPostedLocked,
    RecycleEntityUnknown,
    RestoreConflict,
    RestoreParentDeleted,
    VersionConflict,
)
from app.framework.record import BaseRecord
from app.framework.scope import active_company_criteria, scope_criteria

logger = logging.getLogger(__name__)

UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
PURGE_JOB_NAME = "recycle.purge_expired"


# ------------------------------------------------------------------ registri model & relasi


def record_models() -> dict[str, type[BaseRecord]]:
    """Semua model `BaseRecord` terpetakan, kunci = nama tabel (= `entity_type` audit)."""
    found: dict[str, type[BaseRecord]] = {}
    stack = list(BaseRecord.__subclasses__())
    while stack:
        cls = stack.pop()
        stack.extend(cls.__subclasses__())
        table = getattr(cls, "__tablename__", None)
        if table is not None and hasattr(cls, "__mapper__"):
            found[table] = cls
    return found


def get_model(entity_type: str) -> type[BaseRecord]:
    model = record_models().get(entity_type)
    if model is None:
        raise RecycleEntityUnknown()
    return model


def module_of(model: type[BaseRecord]) -> str | None:
    explicit = getattr(model, "__recycle_module__", None)
    if explicit is not None:
        return str(explicit)
    parts = model.__module__.split(".")
    return parts[2] if len(parts) > 2 and parts[:2] == ["app", "modules"] else None


def _fk_columns(
    child: type[BaseRecord], parent_table: str
) -> list[tuple[type[BaseRecord], str]] | None:
    """Atribut FK (non-`tenant_id`) pada `child` yang merujuk `parent_table`."""
    table = sa.inspect(child).local_table
    mapper = sa.inspect(child)
    attrs: list[tuple[type[BaseRecord], str]] = []
    for constraint in table.foreign_key_constraints:
        if constraint.referred_table.name != parent_table:
            continue
        for element in constraint.elements:
            if element.parent.name != "tenant_id":
                attrs.append((child, mapper.get_property_by_column(element.parent).key))
    return attrs or None


def recycle_children(model: type[BaseRecord]) -> list[tuple[type[BaseRecord], str]]:
    """Pasangan (model anak, atribut FK) dari `__recycle_children__`; salah konfigurasi → error."""
    names: Iterable[str] = getattr(model, "__recycle_children__", ())
    parent_table = sa.inspect(model).local_table.name
    out: list[tuple[type[BaseRecord], str]] = []
    for name in names:
        child = get_model(name)
        columns = _fk_columns(child, parent_table)
        if columns is None:
            raise ValueError(f"{name} has no foreign key to {parent_table}")
        out.extend(columns)
    return out


def _parents(model: type[BaseRecord]) -> list[tuple[type[BaseRecord], str]]:
    """(model induk, atribut FK pada `model`) untuk FK `model` → model bisnis lain."""
    models = record_models()
    mapper = sa.inspect(model)
    out: list[tuple[type[BaseRecord], str]] = []
    for constraint in mapper.local_table.foreign_key_constraints:
        parent = models.get(constraint.referred_table.name)
        if parent is None:
            continue
        for element in constraint.elements:
            if element.parent.name != "tenant_id":
                out.append((parent, mapper.get_property_by_column(element.parent).key))
    return out


def is_posted(record: BaseRecord) -> bool:
    hook = getattr(record, "is_posted", None)
    if callable(hook):
        return bool(hook())
    statuses = getattr(type(record), "__posted_statuses__", None)
    if not statuses:
        return False
    column = getattr(type(record), "__posted_column__", "status")
    return getattr(record, column, None) in statuses


def ensure_deletable(record: BaseRecord) -> None:
    if is_posted(record):
        raise RecordPostedLocked()


def _scoped(model: type[BaseRecord], stmt: sa.Select[Any]) -> sa.Select[Any]:
    """Batasi ke company aktif & scope data user (sama dengan `TenantRepository.select`)."""
    ctx = get_context()
    if ctx is not None:
        stmt = stmt.where(active_company_criteria(model, ctx.company_id))
        if ctx.scope is not None:
            stmt = stmt.where(scope_criteria(model, ctx.scope))
    return stmt


# ------------------------------------------------------------------ soft delete berantai


async def collect_cascade(
    session: AsyncSession, record: BaseRecord, _seen: set[tuple[str, UUID]] | None = None
) -> list[BaseRecord]:
    """Anak aktif (rekursif) yang ikut terhapus; menolak bila ada yang terposting."""
    seen = _seen if _seen is not None else set()
    out: list[BaseRecord] = []
    for child_model, fk_attr in recycle_children(type(record)):
        stmt = sa.select(child_model).where(
            getattr(child_model, fk_attr) == record.id,
            child_model.tenant_id == require_tenant_id(),
            child_model.deleted_at.is_(None),
        )
        for child in (await session.scalars(stmt)).all():
            key = (child_model.__tablename__, child.id)  # type: ignore[attr-defined]
            if key in seen:
                continue
            seen.add(key)
            ensure_deletable(child)
            out.append(child)
            out.extend(await collect_cascade(session, child, seen))
    return out


def mark_deleted(record: BaseRecord, batch_id: UUID, *, at: datetime | None = None) -> None:
    record.deleted_at = at or datetime.now(UTC)
    record.deleted_by = current_user_id()
    record.delete_batch_id = batch_id


# ------------------------------------------------------------------ Recycle Bin service


@dataclass(frozen=True, slots=True)
class DeletedRecord:
    entity_type: str
    id: UUID
    label: str | None
    deleted_at: datetime
    deleted_by: UUID | None
    delete_batch_id: UUID | None
    purge_at: datetime | None  # None = dikecualikan dari purge (retensi legal)


@dataclass(frozen=True, slots=True)
class DeletedPage:
    items: Sequence[DeletedRecord]
    page: int
    page_size: int
    has_more: bool


@dataclass(frozen=True, slots=True)
class RestoreOutcome:
    entity_type: str
    id: UUID
    ok: bool
    code: str | None = None  # kode error domain bila gagal
    restored: tuple[tuple[str, UUID], ...] = ()  # (entity_type, id) termasuk anak sebatch


@dataclass(slots=True)
class PurgeSummary:
    purged: int = 0
    skipped: int = 0
    purged_ids: list[tuple[str, UUID]] = field(default_factory=list)


class RecycleBinService:
    def __init__(self, session: AsyncSession, *, retention_days: int = 30) -> None:
        if retention_days < 1:
            raise ValueError("retention_days must be >= 1")
        self.session = session
        self.retention = timedelta(days=retention_days)
        self._privileges: dict[str, bool] = {}

    # -------------------------------------------------------------- baca

    def _deleted_select(self, model: type[BaseRecord]) -> sa.Select[Any]:
        stmt = sa.select(model).where(
            model.tenant_id == require_tenant_id(), model.deleted_at.is_not(None)
        )
        return _scoped(model, stmt)

    async def _load_deleted(self, model: type[BaseRecord], id: UUID) -> BaseRecord:
        await ensure_tenant_bound(self.session)
        stmt = (
            self._deleted_select(model)
            .where(model.id == id)
            .execution_options(populate_existing=True)
        )
        record: BaseRecord | None = (await self.session.execute(stmt)).scalar_one_or_none()
        if record is None:
            raise RecordNotFound()  # tak ada / belum dihapus / tenant lain / di luar scope
        return record

    def _to_item(self, entity_type: str, record: BaseRecord) -> DeletedRecord:
        model = type(record)
        deleted_at = record.deleted_at
        assert deleted_at is not None
        search = getattr(model, "__recycle_search__", ())
        label = str(getattr(record, search[0])) if search and getattr(record, search[0]) else None
        exempt = bool(getattr(model, "__purge_exempt__", False))
        return DeletedRecord(
            entity_type=entity_type,
            id=record.id,
            label=label,
            deleted_at=deleted_at,
            deleted_by=record.deleted_by,
            delete_batch_id=record.delete_batch_id,
            purge_at=None if exempt else deleted_at + self.retention,
        )

    async def list_deleted(
        self,
        entity_type: str | None = None,
        *,
        module: str | None = None,
        query: str | None = None,
        deleted_by: UUID | None = None,
        deleted_from: datetime | None = None,
        deleted_to: datetime | None = None,
        batch_id: UUID | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> DeletedPage:
        """Recycle Bin per model (`entity_type`) atau global; terbaru dihapus lebih dulu."""
        if page < 1:
            raise ValueError("page must be >= 1")
        if not 1 <= page_size <= MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        await ensure_tenant_bound(self.session)
        models = record_models()
        if entity_type is not None:
            models = {entity_type: get_model(entity_type)}
        horizon = page * page_size + 1
        rows: list[tuple[datetime, UUID, str, BaseRecord]] = []
        for name, model in sorted(models.items()):
            if module is not None and module_of(model) != module:
                continue
            if entity_type is None and not await self._has_privilege(model, "SELECT"):
                continue  # global: lewati tabel yang tak terbaca role aplikasi
            stmt = self._deleted_select(model)
            if query:
                cols = getattr(model, "__recycle_search__", ())
                if not cols:
                    continue
                escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                stmt = stmt.where(
                    sa.or_(*(getattr(model, c).ilike(f"%{escaped}%", escape="\\") for c in cols))
                )
            if deleted_by is not None:
                stmt = stmt.where(model.deleted_by == deleted_by)
            if deleted_from is not None:
                stmt = stmt.where(model.deleted_at >= deleted_from)
            if deleted_to is not None:
                stmt = stmt.where(model.deleted_at <= deleted_to)
            if batch_id is not None:
                stmt = stmt.where(model.delete_batch_id == batch_id)
            stmt = stmt.order_by(model.deleted_at.desc(), model.id.desc()).limit(horizon)
            for record in (await self.session.scalars(stmt)).all():
                assert record.deleted_at is not None
                rows.append((record.deleted_at, record.id, name, record))
        rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
        start = (page - 1) * page_size
        window = rows[start : start + page_size]
        return DeletedPage(
            items=[self._to_item(name, rec) for _, _, name, rec in window],
            page=page,
            page_size=page_size,
            has_more=len(rows) > start + page_size,
        )

    # -------------------------------------------------------------- restore

    async def restore(self, entity_type: str, id: UUID) -> RestoreOutcome:
        """Pulihkan satu record + anak sebatch. Gagal → error domain, tak ada perubahan tersisa."""
        model = get_model(entity_type)
        restored: list[tuple[str, UUID]] = []
        try:
            async with self.session.begin_nested():  # savepoint: gagal = semua batal
                record = await self._load_deleted(model, id)
                await self._restore_tree(record, restored, record.delete_batch_id)
        except IntegrityError as exc:
            self._raise_restore_error(exc)
        except StaleDataError as exc:
            raise VersionConflict() from exc
        return RestoreOutcome(entity_type, id, True, restored=tuple(restored))

    async def restore_many(self, items: Sequence[tuple[str, UUID]]) -> list[RestoreOutcome]:
        """Pulihkan banyak; tiap item atomik sendiri, kegagalan satu tidak menghentikan lainnya."""
        outcomes: list[RestoreOutcome] = []
        for entity_type, id in items:
            try:
                outcomes.append(await self.restore(entity_type, id))
            except ProblemError as exc:
                outcomes.append(RestoreOutcome(entity_type, id, False, code=exc.code))
        return outcomes

    @staticmethod
    def _raise_restore_error(exc: IntegrityError) -> None:
        orig = exc.orig
        state = getattr(orig, "sqlstate", None)
        driver = getattr(orig, "driver_exception", None) or getattr(orig, "__cause__", None)
        constraint = getattr(driver, "constraint_name", None) or getattr(
            getattr(orig, "diag", None), "constraint_name", None
        )
        if state == UNIQUE_VIOLATION:
            raise RestoreConflict(constraint) from exc
        if state == FOREIGN_KEY_VIOLATION:
            raise RestoreParentDeleted() from exc
        raise exc

    async def _ensure_parents_active(self, record: BaseRecord) -> None:
        for parent_model, fk_attr in _parents(type(record)):
            parent_id = getattr(record, fk_attr)
            if parent_id is None:
                continue
            stmt = sa.select(parent_model.id).where(
                parent_model.id == parent_id,
                parent_model.tenant_id == require_tenant_id(),
                parent_model.deleted_at.is_not(None),
            )
            if (await self.session.scalar(stmt)) is not None:
                raise RestoreParentDeleted()

    async def _restore_tree(
        self, record: BaseRecord, restored: list[tuple[str, UUID]], batch_id: UUID | None
    ) -> None:
        model = type(record)
        await self._ensure_parents_active(record)
        record.deleted_at = None
        record.deleted_by = None
        record.delete_batch_id = None
        await self.session.flush()  # unique parsial dicek DB di sini
        restored.append((model.__tablename__, record.id))  # type: ignore[attr-defined]
        if batch_id is None:
            return
        for child_model, fk_attr in recycle_children(model):
            stmt = (
                self._deleted_select(child_model)
                .where(
                    getattr(child_model, fk_attr) == record.id,
                    child_model.delete_batch_id == batch_id,
                )
                .execution_options(populate_existing=True)
            )
            for child in (await self.session.scalars(stmt)).all():
                await self._restore_tree(child, restored, batch_id)

    # -------------------------------------------------------------- purge

    async def _has_privilege(self, model: type[BaseRecord], privilege: str) -> bool:
        """Hak role aplikasi pada tabel model (cache); tabel tak ada / tanpa hak = False."""
        table: str = model.__tablename__  # type: ignore[attr-defined]
        key = f"{privilege}:{table}"
        if key not in self._privileges:
            result = await self.session.scalar(
                sa.text("SELECT has_table_privilege(current_user, to_regclass(:t), :p)"),
                {"t": table, "p": privilege},
            )
            self._privileges[key] = bool(result)
        return self._privileges[key]

    async def _has_delete_privilege(self, model: type[BaseRecord]) -> bool:
        return await self._has_privilege(model, "DELETE")

    async def purge(self, entity_type: str, id: UUID) -> PurgeSummary:
        """Hapus permanen satu record terhapus (+ anak terhapusnya). Tercatat sebagai `purge`."""
        model = get_model(entity_type)
        return await self._purge_one(model, id, cutoff=None)

    async def purge_many(self, items: Sequence[tuple[str, UUID]]) -> list[tuple[str, UUID, str]]:
        """Purge banyak; kembalikan (entity_type, id, kode error) untuk yang gagal."""
        failures: list[tuple[str, UUID, str]] = []
        for entity_type, id in items:
            try:
                await self.purge(entity_type, id)
            except ProblemError as exc:
                failures.append((entity_type, id, exc.code))
        return failures

    async def _purge_one(
        self, model: type[BaseRecord], id: UUID, *, cutoff: datetime | None
    ) -> PurgeSummary:
        summary = PurgeSummary()
        try:
            async with self.session.begin_nested():
                record = await self._load_deleted(model, id)
                await self._purge_tree(record, cutoff, summary)
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == FOREIGN_KEY_VIOLATION:
                raise PurgeBlocked() from exc
            raise
        finally:
            self.session.info.pop(PURGE_INFO_KEY, None)
        return summary

    async def _purge_tree(
        self, record: BaseRecord, cutoff: datetime | None, summary: PurgeSummary
    ) -> None:
        model = type(record)
        if getattr(model, "__purge_exempt__", False):
            raise PurgeExempt()
        if not await self._has_delete_privilege(model):
            raise PurgeUnsupported()
        for child_model, fk_attr in recycle_children(model):
            stmt = sa.select(child_model).where(
                getattr(child_model, fk_attr) == record.id,
                child_model.tenant_id == require_tenant_id(),
            )
            for child in (await self.session.scalars(stmt)).all():
                # Anak aktif / belum lewat retensi menahan purge induk (FK tak boleh yatim).
                if child.deleted_at is None or (cutoff is not None and child.deleted_at > cutoff):
                    raise PurgeBlocked()
                await self._purge_tree(child, cutoff, summary)
        self.session.info.setdefault(PURGE_INFO_KEY, set()).add(record)
        await self.session.delete(record)
        await self.session.flush()  # anak lebih dulu dari induk; FK/hak DB dicek di sini
        summary.purged += 1
        summary.purged_ids.append((model.__tablename__, record.id))  # type: ignore[attr-defined]

    async def purge_expired(
        self, *, now: datetime | None = None, limit_per_model: int = 200
    ) -> PurgeSummary:
        """Purge record terhapus yang melewati retensi (untuk job). Yang tak bisa dilewati."""
        await ensure_tenant_bound(self.session)
        cutoff = (now or datetime.now(UTC)) - self.retention
        total = PurgeSummary()
        for name, model in sorted(record_models().items()):
            if getattr(model, "__purge_exempt__", False) or not await self._has_delete_privilege(
                model
            ):
                continue
            stmt = (
                sa.select(model.id)
                .where(
                    model.tenant_id == require_tenant_id(),
                    model.deleted_at.is_not(None),
                    model.deleted_at <= cutoff,
                )
                .order_by(model.deleted_at)
                .limit(limit_per_model)
            )
            for id in (await self.session.scalars(stmt)).all():
                try:
                    part = await self._purge_one(model, id, cutoff=cutoff)
                except RecordNotFound:
                    continue  # sudah ikut terhapus sebagai anak induknya
                except ProblemError as exc:
                    logger.info("recycle purge skipped %s %s: %s", name, id, exc.code)
                    total.skipped += 1
                    continue
                total.purged += part.purged
                total.purged_ids.extend(part.purged_ids)
        return total


# ------------------------------------------------------------------ job purge (JobQueue port)


async def enqueue_purge_job(
    queue: JobQueue,
    *,
    retention_days: int | None = None,
    run_at: datetime | None = None,
) -> str:
    """Jadwalkan purge untuk tenant konteks; satu job per hari (idempotency key tanggal UTC)."""
    when = run_at or datetime.now(UTC)
    payload: dict[str, Any] = {}
    if retention_days is not None:
        payload["retention_days"] = retention_days
    return await queue.enqueue(
        PURGE_JOB_NAME,
        payload,
        run_at=run_at,
        idempotency_key=f"{PURGE_JOB_NAME}:{when.date().isoformat()}",
    )


async def run_purge_job(
    session_factory: async_sessionmaker[AsyncSession],
    payload: dict[str, Any],
    *,
    default_retention_days: int = 30,
    now: datetime | None = None,
) -> PurgeSummary:
    """Isi handler job: dijalankan runner dalam `tenant_context` tenant job; satu transaksi."""
    retention = int(payload.get("retention_days") or default_retention_days)
    async with session_factory() as session:
        summary = await RecycleBinService(session, retention_days=retention).purge_expired(now=now)
        await session.commit()
    return summary


@job_handlers.register(PURGE_JOB_NAME)
async def _purge_expired_handler(payload: dict[str, Any]) -> None:
    from app.core.config import get_settings
    from app.core.db import get_engine

    factory = async_sessionmaker(get_engine(), expire_on_commit=False)
    await run_purge_job(
        factory, payload, default_retention_days=get_settings().recycle_retention_days
    )


__all__ = [
    "PURGE_JOB_NAME",
    "DeletedPage",
    "DeletedRecord",
    "PurgeSummary",
    "RecycleBinService",
    "RestoreOutcome",
    "collect_cascade",
    "enqueue_purge_job",
    "ensure_deletable",
    "is_posted",
    "mark_deleted",
    "record_models",
]
