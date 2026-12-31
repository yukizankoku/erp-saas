"""Soft delete berantai, Recycle Bin, restore & purge (PRD §7.7 CORE-REC-01..06; ADR 0013).

Deklarasi model (semua opsional, atribut kelas):

- `__recycle_children__ = ("tabel_anak", ...)`: anak yang ikut terhapus/pulih bersama induk
  (nama tabel; kolom FK dicari dari `tenant_fk` anak ke tabel induk). Anak sebuah dokumen adalah
  barisnya: ikut terkunci bersama dokumennya (`framework.documents`). Anak yang terhapus oleh
  satu `soft_delete` memakai `delete_batch_id` yang sama; restore induk memulihkan anak dari batch
  itu saja (anak yang dihapus lebih dulu/terpisah tetap di Recycle Bin).
- `__detail_children__ = ("tabel_anak", ...)`: sama dalam hal hapus/pulih/purge, tetapi datanya
  rincian master (mis. alamat kontak), bukan baris dokumen: tidak ikut kunci dan persetujuan.
- `__inherits__ = ("contact_id", ("branch_id",))` (di anak): kolom cakupan yang selalu sama dengan
  induk; diisi dan diperbarui `ResourceService`.
- `__posted_statuses__ = frozenset({"posted"})` (+ `__posted_column__`, default `status`) atau
  metode `is_posted()`: record terposting tak boleh dihapus (`record.posted_locked`, 422).
- `__purge_exempt__ = True`: dikecualikan dari purge (retensi legal, mis. dokumen keuangan/pajak).
- `__recycle_search__ = ("code", "name")`: kolom teks yang dicari filter `query` (ILIKE).
- `__attachment_parent__ = "org.company"`: kunci registry `ParentAccessChecker` model ini; purge
  menandai lampirannya `rejected` agar GC menghapus objek (tanpa ini purge ber-lampiran ditolak);
  restore memulihkan lampiran dari batch yang sama, dalam batas kuota byte paket.
- `__purge_storage_keys__ = ("logo_key",)`: kolom kunci objek storage yang dijadwalkan dihapus saat
  purge (butuh `__attachment_parent__`).
- Tabel pengaturan (seri nomor, alur persetujuan, kurs, cakupan akses, ...) memakai FK
  `ondelete="CASCADE"` ke company/cabang/gudang: DB menghapusnya bersama induk yang di-purge, dan
  jumlahnya dicatat di audit. Dokumen dan pengajuan tetap `RESTRICT`, jadi menahan purge.
- `__recycle_module__`: kunci modul untuk filter per-modul (default: dari `app.modules.<m>`).

Service tidak commit (transaksi milik pemanggil). Restore/purge satu record memakai savepoint:
bila gagal (unique bentrok, induk terhapus, FK) seluruh perubahan record itu dibatalkan. Purge =
DELETE fisik lewat ORM (`session.delete`) → baris audit `purge` (listener `after_flush`).
"""

import logging
from collections.abc import AsyncIterator, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased
from sqlalchemy.orm.exc import StaleDataError

from app.core.iam.registry import registry
from app.core.ports.jobs import JobQueue, job_handlers
from app.core.ports.storage import InvalidStorageKey, assert_tenant_owned, tenant_key
from app.core.tenancy.context import current_user_id, get_context, require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.approval import reopen_on_change
from app.framework.audit.recorder import PURGE_INFO_KEY, record_event
from app.framework.errors import (
    TRANSIENT_LOCK_SQLSTATES,
    InvalidInput,
    PermissionDenied,
    ProblemError,
    PurgeAttachmentsUnmapped,
    PurgeBlocked,
    PurgeExempt,
    PurgeUnsupported,
    RecordNotFound,
    RecordPostedLocked,
    RecycleEntityUnknown,
    RestoreConflict,
    RestoreParentDeleted,
    ScopeDenied,
    VersionConflict,
)
from app.framework.plan_quota import ensure_record_capacity, prepare_quota_lock
from app.framework.record import BaseRecord
from app.framework.scope import (
    active_company_criteria,
    row_in_scope,
    scope_columns,
    scope_criteria,
)

logger = logging.getLogger(__name__)

UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MAX_WINDOW = 5000  # page * page_size maksimum (listing global menggabung di memori)
PURGE_JOB_NAME = "recycle.purge_expired"
# Satu baris yang lama dikunci tidak boleh menggantung job; setelan pemanggil dihormati.
_PURGE_LOCK_TIMEOUT = sa.text(
    "SELECT set_config('lock_timeout', '3s', true) WHERE current_setting('lock_timeout') = '0'"
)
# Batas satu run, jauh di bawah lease job (15 menit): tunggu kunci dan record yang tertahan berlaku
# per record, jadi tanpa ini run bisa melampaui lease.
PURGE_TIME_BUDGET_SECONDS = 300.0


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


def recyclable_models() -> dict[str, type[BaseRecord]]:
    """Hanya model yang opt-in `__recyclable__ = True` (default tidak: IAM/enablement/auth dst.)."""
    return {n: m for n, m in record_models().items() if getattr(m, "__recyclable__", False)}


def settings_of(model: type[BaseRecord]) -> list[sa.ForeignKeyConstraint]:
    """FK tabel pengaturan ke `model`: barisnya dihapus DB (`ON DELETE CASCADE`) saat purge."""
    parent: sa.Table = model.__table__  # type: ignore[attr-defined]
    return [
        fk
        for _, table in sorted(parent.metadata.tables.items())
        for fk in sorted(table.foreign_key_constraints, key=lambda fk: str(fk.name))
        if fk.referred_table is parent and (fk.ondelete or "").upper() == "CASCADE"
    ]


def violation(exc: IntegrityError, attribute: str) -> str | None:
    """`constraint_name` / `table_name` dari galat driver (asyncpg atau psycopg)."""
    orig = exc.orig
    driver = getattr(orig, "driver_exception", None) or getattr(orig, "__cause__", None)
    return getattr(driver, attribute, None) or getattr(getattr(orig, "diag", None), attribute, None)


def get_model(entity_type: str) -> type[BaseRecord]:
    """Model Recycle Bin; tak terdaftar ≡ tak recyclable (`recycle.entity_unknown`)."""
    model = recyclable_models().get(entity_type)
    if model is None:
        raise RecycleEntityUnknown()
    return model


def _any_model(table: str) -> type[BaseRecord]:
    """Pencarian internal (anak terdeklarasi / induk FK), tanpa syarat recyclable."""
    model = record_models().get(table)
    if model is None:
        raise ValueError(f"unknown record table: {table}")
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


def child_tables(model: type[BaseRecord]) -> tuple[str, ...]:
    """Tabel anak yang ikut terhapus/pulih: baris dokumen dan rincian master."""
    return (
        *getattr(model, "__recycle_children__", ()),
        *getattr(model, "__detail_children__", ()),
    )


def recycle_children(model: type[BaseRecord]) -> list[tuple[type[BaseRecord], str]]:
    """Pasangan (model anak, atribut FK) dari `child_tables`; salah konfigurasi → error."""
    names = child_tables(model)
    parent_table = sa.inspect(model).local_table.name
    out: list[tuple[type[BaseRecord], str]] = []
    for name in names:
        child = _any_model(name)
        columns = _fk_columns(child, parent_table)
        if columns is None:
            raise ValueError(f"{name} has no foreign key to {parent_table}")
        out.extend(columns)
    return out


def parents_of(model: type[BaseRecord]) -> list[tuple[type[BaseRecord], str]]:
    """(model induk, atribut FK pada `model`) untuk FK `model` → model bisnis lain."""
    models = record_models()
    mapper = sa.inspect(model)
    out: list[tuple[type[BaseRecord], str]] = []
    for constraint in mapper.local_table.foreign_key_constraints:
        parent = models.get(constraint.referred_table.name)
        if parent is None:
            continue
        for element in constraint.elements:
            # Hanya pasangan yang merujuk kolom `id` induk (FK komposit `company_id, branch_id`
            # → `branches.company_id, branches.id`: `company_id` bukan id cabang).
            if element.column.name == "id" and element.parent.name != "tenant_id":
                out.append((parent, mapper.get_property_by_column(element.parent).key))
    return out


def owners_of(model: type[BaseRecord]) -> list[tuple[type[BaseRecord], str]]:
    """`parents_of` yang mencantumkan `model` di `__recycle_children__`: `model` barisnya."""
    table: str = model.__tablename__  # type: ignore[attr-defined]
    return [
        (parent, fk_attr)
        for parent, fk_attr in parents_of(model)
        if table in getattr(parent, "__recycle_children__", ())
    ]


def _cascade_owners_of(model: type[BaseRecord]) -> list[tuple[type[BaseRecord], str]]:
    """`parents_of` yang membawa `model` saat dihapus (baris maupun rincian)."""
    table: str = model.__tablename__  # type: ignore[attr-defined]
    return [(parent, fk) for parent, fk in parents_of(model) if table in child_tables(parent)]


_moving: ContextVar[tuple[BaseRecord, ...]] = ContextVar("recycle_moving", default=())


@contextmanager
def together_with(parent: BaseRecord) -> Iterator[None]:
    """Anak yang terhapus/pulih di dalam blok ini mengikuti `parent`: isi dokumennya utuh, jadi
    `framework.documents` tidak menganggapnya perubahan baris."""
    token = _moving.set((*_moving.get(), parent))
    try:
        yield
    finally:
        _moving.reset(token)


def moves_together(model: type[BaseRecord], id: UUID) -> bool:
    return any(type(record) is model and record.id == id for record in _moving.get())


def _awaits_parent_purge(model: type[BaseRecord]) -> list[sa.ColumnElement[bool]]:
    """Baris yang terhapus sebatch dengan induk yang masih di bin: hanya ikut purge induknya."""
    out: list[sa.ColumnElement[bool]] = []
    for parent_model, fk_attr in _cascade_owners_of(model):
        parent = aliased(parent_model)
        out.append(
            sa.exists().where(
                parent.id == getattr(model, fk_attr),
                parent.tenant_id == model.tenant_id,
                parent.deleted_at.is_not(None),
                parent.delete_batch_id == model.delete_batch_id,
            )
        )
    return out


def _skip_reason(exc: Exception) -> str | None:
    """Alasan record boleh dilewati job purge; None = galat lain, harus dilempar."""
    if isinstance(exc, ProblemError):
        return exc.code
    if isinstance(exc, StaleDataError):  # anaknya berubah di antara baca dan DELETE
        return "stale"
    state = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return f"lock {state}" if state in TRANSIENT_LOCK_SQLSTATES else None


def storage_key_allowed(model: type[BaseRecord], column: str, record_id: UUID, key: str) -> bool:
    """Kunci milik tenant konteks & berprefiks `__storage_key_prefixes__[column]` (fail-closed)."""
    template: str | None = getattr(model, "__storage_key_prefixes__", {}).get(column)
    if template is None:
        return False
    try:
        prefix = tenant_key(*template.format(id=record_id).strip("/").split("/")) + "/"
        assert_tenant_owned(key)
    except InvalidStorageKey:
        return False
    return key.startswith(prefix) and len(key) > len(prefix)


async def _storage_key_releasable(
    session: AsyncSession, record: BaseRecord, column: str, key: str
) -> bool:
    """Kunci boleh dihapus GC: berprefiks kolom (milik record ini) dan tak dirujuk record lain
    (hidup maupun di Recycle Bin; logo bersama) maupun lampiran hidup. Selain itu dilewati
    (kunci tak ditulis ke log)."""
    from app.framework.attachments.repository import AttachmentRepository  # lokal: melingkar

    model = type(record)
    if not storage_key_allowed(model, column, record.id, key):
        logger.warning("storage key gc: key outside column prefix, skipped (%s)", column)
        return False
    col = getattr(model, column)
    shared = await session.scalar(
        sa.select(model.id)
        .where(
            model.tenant_id == require_tenant_id(),
            col == key,
            model.id != record.id,
            # Termasuk record di Recycle Bin: restore-nya kelak tetap menemukan objeknya.
        )
        .limit(1)
    )
    in_use = await AttachmentRepository(session).key_in_use(key, exclude_parent=record.id)
    if shared is not None or in_use:
        logger.warning("storage key gc: key still referenced, skipped (%s)", column)
        return False
    return True


async def storage_key_reusable(session: AsyncSession, key: str) -> bool:
    """False bila `key` sudah dijadwalkan/dihapus GC: memasangnya lagi akan menunjuk objek yang
    (akan) hilang, jadi penulis kolom kunci storage wajib menolaknya (#157)."""
    from app.framework.attachments.repository import AttachmentRepository  # lokal: melingkar

    return not await AttachmentRepository(session).key_scheduled_for_gc(key)


async def release_replaced_storage_key(
    session: AsyncSession, record: BaseRecord, column: str, old_key: str | None
) -> bool:
    """Kunci lama kolom `__purge_storage_keys__` yang diganti/dikosongkan → jadwalkan GC (#157).

    Dipanggil service induk di transaksi yang sama dengan UPDATE (rollback = tak terjadwal).
    Butuh `__attachment_parent__` model; kunci tak sah/masih dirujuk dilewati. True = terjadwal.
    """
    from app.framework.attachments.repository import AttachmentRepository  # lokal: melingkar

    model = type(record)
    parent_model: str | None = getattr(model, "__attachment_parent__", None)
    if (
        not old_key
        or parent_model is None
        or column not in getattr(model, "__purge_storage_keys__", ())
        or getattr(record, column, None) == old_key
    ):
        return False
    if not await _storage_key_releasable(session, record, column, old_key):
        return False
    if not await storage_key_reusable(session, old_key):
        return False  # sudah terjadwal (baris ganda tak perlu)
    await AttachmentRepository(session).schedule_storage_keys(
        parent_model, record.id, (old_key,), reason="replaced"
    )
    return True


def _company_of(record: BaseRecord) -> UUID | None:
    """Company pemilik: kolom `company_id`, atau id record sendiri bila tabelnya `companies`."""
    if getattr(type(record), "__tablename__", None) == "companies":
        return record.id
    value = getattr(record, "company_id", None)
    return value if isinstance(value, UUID) else None


def can_be_posted(model: type[BaseRecord]) -> bool:
    """Model yang punya keadaan "terposting" (`is_posted()` atau `__posted_statuses__`)."""
    return callable(getattr(model, "is_posted", None)) or bool(
        getattr(model, "__posted_statuses__", None)
    )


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
    company_id: UUID | None = None  # company pemilik record (None = tenant-wide / tanpa company)


@dataclass(frozen=True, slots=True)
class DeletedPage:
    items: Sequence[DeletedRecord]
    page: int
    page_size: int
    has_more: bool
    models: tuple[str, ...]  # jenis yang boleh dilihat pemanggil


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
    def __init__(
        self,
        session: AsyncSession,
        *,
        permissions: Collection[str] = (),
        retention_days: int = 30,
        attachment_pending_ttl_seconds: int = 3600,
        system: bool = False,
    ) -> None:
        """`permissions` = permission pemanggil dari `AccessContext` (jangan literal); kosong =
        ditolak semua (fail-closed). `system=True` hanya untuk job/platform (lihat `.system`)."""
        if retention_days < 1:
            raise ValueError("retention_days must be >= 1")
        self.session = session
        self.retention = timedelta(days=retention_days)
        self._attachment_pending_ttl_seconds = attachment_pending_ttl_seconds
        self._permissions = frozenset(permissions)
        self._system = system
        self._privileges: dict[str, bool] = {}

    @classmethod
    def system(cls, session: AsyncSession, *, retention_days: int = 30) -> "RecycleBinService":
        """Tanpa pemeriksaan permission/modul (job purge, test); jangan dari input request."""
        return cls(session, retention_days=retention_days, system=True)

    # -------------------------------------------------------------- otorisasi per entitas

    @staticmethod
    def entity_permission(model: type[BaseRecord], action: str) -> str | None:
        """Kode permission entitas: `__recycle_permissions__[action]`, atau konvensi
        `<modul>.<tabel>.<aksi>` bila terdaftar; selain itu None (fail-closed)."""
        declared: Mapping[str, str] = getattr(model, "__recycle_permissions__", {})
        code = declared.get(action)
        if code is None:
            module = module_of(model)
            code = f"{module}.{model.__tablename__}.{action}" if module else None  # type: ignore[attr-defined]
        return code if code is not None and registry.is_registered(code) else None

    def _allowed(self, model: type[BaseRecord], recycle_action: str, entity_action: str) -> bool:
        if self._system:
            return True
        entity = self.entity_permission(model, entity_action)
        return (
            f"core.recycle.{recycle_action}" in self._permissions
            and entity is not None
            and entity in self._permissions
        )

    async def _module_enabled(self, model: type[BaseRecord]) -> bool:
        """Modul non-core pemilik model harus aktif (ADR 0012); core/tanpa modul selalu lolos."""
        from app.modules.enablement.service import module_enabled  # lokal: hindari impor melingkar

        return await module_enabled(self.session, module_of(model))

    async def _authorize(
        self, model: type[BaseRecord], recycle_action: str, entity_action: str
    ) -> None:
        if self._system:
            return
        if not self._allowed(model, recycle_action, entity_action):
            raise PermissionDenied()
        if not await self._module_enabled(model):
            raise RecycleEntityUnknown()

    # -------------------------------------------------------------- baca

    def _deleted_select(self, model: type[BaseRecord]) -> sa.Select[Any]:
        stmt = sa.select(model).where(
            model.tenant_id == require_tenant_id(), model.deleted_at.is_not(None)
        )
        return _scoped(model, stmt)

    async def _load_deleted(
        self, model: type[BaseRecord], id: UUID, *, lock: bool = False
    ) -> BaseRecord:
        await ensure_tenant_bound(self.session)
        stmt = (
            self._deleted_select(model)
            .where(model.id == id)
            .execution_options(populate_existing=True)
        )
        if lock:
            stmt = stmt.with_for_update()
        record: BaseRecord | None = (await self.session.execute(stmt)).scalar_one_or_none()
        if record is None:
            raise RecordNotFound()  # tak ada / belum dihapus / tenant lain / di luar scope
        return record

    def _check_write_scope(self, record: BaseRecord) -> None:
        """Restore/purge = tulis: scope-nya sama dengan soft delete, bukan sekadar terlihat (#241).

        Record tanpa cabang/gudang yang mewakili company itu sendiri (`Company`) butuh scope penuh
        company. Tanpa DataScope (job/platform) tidak dibatasi, seperti `check_write_scope`.
        """
        ctx = get_context()
        if self._system or ctx is None or ctx.scope is None or ctx.scope.all:
            return
        model, scope = type(record), ctx.scope
        own_company = dict(scope_columns(model)) == {"company": "id"}
        if (own_company and record.id not in scope.full_companies) or not row_in_scope(
            model, scope, lambda attr: getattr(record, attr)
        ):
            raise ScopeDenied()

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
            company_id=_company_of(record),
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
        if page * page_size > MAX_WINDOW:
            raise InvalidInput()  # 422 `request.invalid`: batasi memori/DB listing (DoS)
        await ensure_tenant_bound(self.session)
        if entity_type is not None:
            await self._authorize(get_model(entity_type), "view", "view")
        viewable = await self._viewable()
        models = viewable if entity_type is None else {entity_type: get_model(entity_type)}
        horizon = page * page_size + 1
        rows: list[tuple[datetime, UUID, str, BaseRecord]] = []
        for name, model in sorted(models.items()):
            if module is not None and module_of(model) != module:
                continue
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
            models=tuple(viewable),
        )

    async def _viewable(self) -> dict[str, type[BaseRecord]]:
        """Jenis yang boleh dilihat pemanggil: berizin, modulnya aktif, dan tabelnya terbaca."""
        return {
            name: model
            for name, model in sorted(recyclable_models().items())
            if self._allowed(model, "view", "view")
            and await self._module_enabled(model)
            and await self._has_privilege(model, "SELECT")
        }

    # -------------------------------------------------------------- restore

    async def restore(self, entity_type: str, id: UUID) -> RestoreOutcome:
        """Pulihkan satu record + anak sebatch. Gagal → error domain, tak ada perubahan tersisa."""
        model = get_model(entity_type)
        await self._authorize(model, "restore", "delete")
        restored: list[tuple[str, UUID]] = []
        try:
            # Memulihkan satu baris dokumen mengubah isinya: persetujuannya gugur (#341).
            with reopen_on_change():
                async with self.session.begin_nested():  # savepoint: gagal = semua batal
                    record = await self._load_deleted(model, id)
                    self._check_write_scope(record)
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
        state = getattr(exc.orig, "sqlstate", None)
        constraint = violation(exc, "constraint_name")
        if state == UNIQUE_VIOLATION:
            raise RestoreConflict(constraint) from exc
        if state == FOREIGN_KEY_VIOLATION:
            raise RestoreParentDeleted() from exc
        raise exc

    async def _ensure_parents_active(self, record: BaseRecord) -> None:
        await prepare_quota_lock(self.session, "parent lock")
        for parent_model, fk_attr in parents_of(type(record)):
            parent_id = getattr(record, fk_attr)
            if parent_id is None:
                continue
            # Induk wajib aktif DAN dalam scope; terhapus / di luar scope / tak ada → pesan sama.
            stmt = _scoped(
                parent_model,
                sa.select(parent_model.id).where(
                    parent_model.id == parent_id,
                    parent_model.tenant_id == require_tenant_id(),
                    parent_model.deleted_at.is_(None),
                ),
            )
            # Penghapusan induk yang sedang berjalan ditunggu (`ResourceRepository.referenced`).
            stmt = stmt.with_for_update(read=True, key_share=True)
            if (await self.session.scalar(stmt)) is None:
                raise RestoreParentDeleted()

    async def _restore_tree(
        self, record: BaseRecord, restored: list[tuple[str, UUID]], batch_id: UUID | None
    ) -> None:
        model = type(record)
        await self._ensure_parents_active(record)
        await ensure_record_capacity(self.session, model)  # restore = penambahan (ADR 0020 §5)
        record.deleted_at = None
        record.deleted_by = None
        record.delete_batch_id = None
        await self.session.flush()  # unique parsial dicek DB di sini
        restored.append((model.__tablename__, record.id))  # type: ignore[attr-defined]
        if batch_id is None:
            return
        await self._restore_attachments(record, batch_id)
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
                with together_with(record):
                    await self._restore_tree(child, restored, batch_id)

    async def _restore_attachments(self, record: BaseRecord, batch_id: UUID) -> None:
        """Lampiran yang terhapus bersama `record` ikut pulih (#238); kuota byte dicek."""
        parent_model: str | None = getattr(type(record), "__attachment_parent__", None)
        if parent_model is None:
            return
        from app.framework.attachments.service import restore_for_parent  # lokal: melingkar

        await restore_for_parent(
            self.session,
            parent_model,
            record.id,
            batch_id,
            pending_ttl_seconds=self._attachment_pending_ttl_seconds,
        )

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
        await self._authorize(model, "purge", "delete")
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
                # Kunci induk dulu, baru lampirannya: urutan sama dengan restore (tanpa deadlock).
                record = await self._load_deleted(model, id, lock=True)
                self._check_write_scope(record)
                if (waiting := _awaits_parent_purge(model)) and await self.session.scalar(
                    sa.select(model.id).where(model.id == id, sa.or_(*waiting))
                ):
                    raise PurgeBlocked()  # induknya masih bisa pulih, dan harus pulih utuh
                await self._purge_tree(record, cutoff, summary)
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == FOREIGN_KEY_VIOLATION:
                blocker = violation(exc, "table_name")  # tabel yang masih merujuk
                raise PurgeBlocked([blocker] if blocker else ()) from exc
            raise
        finally:
            self.session.info.pop(PURGE_INFO_KEY, None)
        return summary

    async def _purge_attachments(self, record: BaseRecord) -> None:
        """Lampiran & objek storage milik record ikut dibersihkan (#125, ADR 0013 addendum).

        Satu transaksi dengan DELETE record: lampiran ditandai `rejected` + baris penjadwalan untuk
        kolom kunci storage (`__purge_storage_keys__`); objek dihapus GC lampiran SETELAH commit.
        Fail-closed: lampiran ada tetapi `__attachment_parent__` model kosong/tak cocok → purge
        ditolak (rollback savepoint), bukan meninggalkan data pribadi yatim (UU PDP).
        """
        from app.framework.attachments.repository import AttachmentRepository  # lokal: melingkar

        attachments = AttachmentRepository(self.session)
        model = type(record)
        parent_model: str | None = getattr(model, "__attachment_parent__", None)
        keys: list[str] = []
        for column in getattr(model, "__purge_storage_keys__", ()):
            value = getattr(record, column, None)
            if not value:
                continue
            candidate = str(value)
            # Hanya kunci berprefiks kolom (milik record ini), tak dirujuk lampiran hidup maupun
            # record hidup lain (logo bersama); selain itu dilewati (kunci tak ditulis ke log).
            if await _storage_key_releasable(self.session, record, column, candidate):
                keys.append(candidate)
        foreign = await attachments.purge_for_parent(
            parent_model, record.id, tuple(keys) if parent_model else ()
        )
        if foreign or (keys and parent_model is None):
            raise PurgeAttachmentsUnmapped()

    async def _release_settings(self, record: BaseRecord) -> None:
        """Pengaturan yang ikut terhapus oleh DB tak lewat ORM: satu baris ringkasan per tabel."""
        from app.framework.custom_fields.service import CustomFieldService  # lokal: melingkar

        model = type(record)
        settings = settings_of(model)
        if not settings:
            return
        if any(fk.table.name == "custom_field_definitions" for fk in settings):
            await CustomFieldService(self.session).keep_personal_marks(record.id)
        counts = [
            sa.select(sa.func.count())
            .where(*(e.parent == getattr(record, e.column.key) for e in fk.elements))
            .scalar_subquery()
            for fk in settings
        ]
        company = scope_columns(model).get("company")
        parent: str = model.__tablename__  # type: ignore[attr-defined]
        for fk, count in zip(
            settings, (await self.session.execute(sa.select(*counts))).one(), strict=True
        ):
            if count:
                await record_event(
                    self.session,
                    "purge",
                    entity_type=fk.table.name,
                    company_id=getattr(record, company) if company else None,
                    details={"parent_model": parent, "parent_id": record.id, "count": count},
                )

    async def _purge_tree(
        self, record: BaseRecord, cutoff: datetime | None, summary: PurgeSummary
    ) -> None:
        model = type(record)
        if getattr(model, "__purge_exempt__", False):
            raise PurgeExempt()
        ensure_deletable(record)  # dokumen terposting tak boleh hilang walau terlanjur di bin
        if not await self._has_delete_privilege(model):
            raise PurgeUnsupported()
        for child_model, fk_attr in recycle_children(model):
            stmt = sa.select(child_model).where(
                getattr(child_model, fk_attr) == record.id,
                child_model.tenant_id == require_tenant_id(),
            )
            children = (await self.session.scalars(stmt)).all()
            visible = set(
                (
                    await self.session.scalars(
                        _scoped(child_model, stmt.with_only_columns(child_model.id))
                    )
                ).all()
            )
            for child in children:
                # Anak aktif / di luar scope / belum lewat retensi menahan purge induk.
                if (
                    child.deleted_at is None
                    or child.id not in visible
                    or (cutoff is not None and child.deleted_at > cutoff)
                ):
                    raise PurgeBlocked([child_model.__tablename__])  # type: ignore[attr-defined]
                await self._purge_tree(child, cutoff, summary)
        await self._purge_attachments(record)
        await self._release_settings(record)
        self.session.info.setdefault(PURGE_INFO_KEY, set()).add(record)
        await self.session.delete(record)
        await self.session.flush()  # anak lebih dulu dari induk; FK/hak DB dicek di sini
        summary.purged += 1
        summary.purged_ids.append((model.__tablename__, record.id))  # type: ignore[attr-defined]

    async def _expired_ids(
        self, model: type[BaseRecord], cutoff: datetime, page_size: int
    ) -> AsyncIterator[UUID]:
        """Id record terhapus yang lewat retensi, tertua dulu. Keyset: record yang dilewati tidak
        menghalangi yang lebih baru."""
        after: tuple[datetime, UUID] | None = None
        while True:
            stmt = (
                sa.select(model.deleted_at, model.id)
                .where(
                    model.tenant_id == require_tenant_id(),
                    model.deleted_at.is_not(None),
                    model.deleted_at <= cutoff,
                    *(sa.not_(waiting) for waiting in _awaits_parent_purge(model)),
                )
                .order_by(model.deleted_at, model.id)
                .limit(page_size)
            )
            if after is not None:
                stmt = stmt.where(sa.tuple_(model.deleted_at, model.id) > sa.tuple_(*after))
            rows = (await self.session.execute(stmt)).all()
            for row in rows:
                yield row.id
            if len(rows) < page_size:
                return
            after = (rows[-1].deleted_at, rows[-1].id)

    async def purge_expired(
        self, *, now: datetime | None = None, limit_per_model: int = 200
    ) -> PurgeSummary:
        """Purge record terhapus yang melewati retensi (untuk job). Yang tak bisa dilewati.

        Record yang sedang dikunci/diubah transaksi lain ikut dilewati (dicoba lagi run berikutnya);
        savepoint per record menjaga hasil record lain. Anak sebatch hanya di-purge lewat induknya,
        agar induk yang dilewati tetap bisa dipulihkan utuh. `limit_per_model` membatasi record yang
        berhasil di-purge, bukan yang dicoba.
        """
        if not self._system:
            raise PermissionDenied()  # hanya job/kode platform
        await ensure_tenant_bound(self.session)
        await self.session.execute(_PURGE_LOCK_TIMEOUT)
        cutoff = (now or datetime.now(UTC)) - self.retention
        started = monotonic()
        total = PurgeSummary()
        for name, model in sorted(recyclable_models().items()):
            if getattr(model, "__purge_exempt__", False) or not await self._has_delete_privilege(
                model
            ):
                continue
            done = 0
            async for id in self._expired_ids(model, cutoff, limit_per_model):
                if monotonic() - started >= PURGE_TIME_BUDGET_SECONDS:
                    logger.warning("recycle purge stopped early: skipped %d", total.skipped)
                    return total
                try:
                    part = await self._purge_one(model, id, cutoff=cutoff)
                except RecordNotFound:
                    continue  # sudah ikut terhapus sebagai anak induknya
                except (ProblemError, StaleDataError, DBAPIError) as exc:
                    if (reason := _skip_reason(exc)) is None:
                        raise
                    logger.info("recycle purge skipped %s %s: %s", name, id, reason)
                    total.skipped += 1
                    continue
                total.purged += part.purged
                total.purged_ids.extend(part.purged_ids)
                done += 1
                if done >= limit_per_model:
                    break
        if total.skipped:
            logger.warning("recycle purge skipped %d expired records", total.skipped)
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
    # Payload hanya boleh memperpanjang retensi, tak boleh memperpendek di bawah setelan.
    retention = max(int(payload.get("retention_days") or 0), default_retention_days)
    async with session_factory() as session:
        summary = await RecycleBinService.system(session, retention_days=retention).purge_expired(
            now=now
        )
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
    "can_be_posted",
    "child_tables",
    "collect_cascade",
    "enqueue_purge_job",
    "ensure_deletable",
    "is_posted",
    "mark_deleted",
    "moves_together",
    "owners_of",
    "parents_of",
    "record_models",
    "recyclable_models",
    "together_with",
]
