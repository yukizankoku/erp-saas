"""Hook approval Record Framework (ADR 0018 §5): spesifikasi dokumen, registry, dan penjaga kunci.

Model dokumen mendeklarasikan `__approval__ = ApprovalSpec(...)` dan kolom `approval_status`
(`approval_status_column()`). Modul ini tidak mengimpor modul bisnis: engine (`modules.approval`)
membaca registry. Dokumen berstatus `pending` terkunci: `TenantRepository.update/soft_delete`
memanggil `ensure_not_approval_locked`, dan listener `before_flush` menolak UPDATE/soft delete
lewat ORM langsung — kecuali transisi status oleh engine (`engine_transition()`).

Persetujuan hanya berlaku untuk isi yang disetujui (#311). Mengubah isi dokumen `approved` harus
memilih: `reopen_on_change()` (perubahan pengguna: status kembali `draft` di flush yang sama) atau
`keep_approval(record)` (langkah lanjutan oleh kode modul, mis. posting). Tanpa pilihan, dan untuk
semua INSERT/UPDATE/DELETE ORM massal, `UnguardedDocumentWrite`: galat program, fail closed.

`approval_editors` (`approval_editors_column()`) mencatat siapa yang membuat atau mengubah isinya
sejak terakhir disetujui orang; mereka tidak boleh menyetujuinya (Keputusan PO 30 Des 2026, #310).
Mengunggah lampiran termasuk mengubah isi (`note_file_editors`, #325), begitu pula baris dokumen
(`line_changed`, dipanggil `framework.documents`, #341).
"""

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    ColumnElement,
    String,
    Uuid,
    all_,
    case,
    event,
    func,
    inspect,
    literal,
    null,
    select,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (
    Mapped,
    Mapper,
    ORMExecuteState,
    Session,
    mapped_column,
    object_session,
)
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.util import identity_key
from sqlalchemy.sql.elements import ClauseElement

from app.core.tenancy.context import current_user_id
from app.framework.errors import ApprovalStatusProtected, RecordApprovalPending
from app.framework.record import SYSTEM_COLUMNS, BaseRecord

APPROVAL_STATUSES = ("draft", "pending", "approved", "rejected", "returned")
PENDING = "pending"
APPROVED = "approved"
SUBMITTABLE = ("draft", "returned")  # `rejected` final (ADR 0018 §5)
EDITORS_COLUMN = "approval_editors"


@dataclass(frozen=True, slots=True)
class ApprovalSpec:
    """`context`: nama field kondisi (`amount`, `branch_id`, ...) -> nama atribut model."""

    document_type: str
    context: Mapping[str, str] = field(default_factory=dict)
    status_column: str = "approval_status"
    company_column: str = "company_id"
    # Templat path relatif untuk tautan notifikasi, mis. "/purchasing/orders/{id}".
    link: str | None = None
    # Atribut yang ditampilkan sebagai nomor/label dokumen di notifikasi dan halaman Persetujuan
    # (opsional). Terlihat tanpa izin melihat datanya: pakai nomor, bukan nama orang atau nominal.
    label_column: str | None = None
    # Izin melihat jenis data ini; kosong = diturunkan dari `__ui__`.
    view_permission: str | None = None
    # Nama jenis data (id, en) untuk teks notifikasi, sama dengan kunci i18n `model.<kunci>`.
    names: tuple[str, str] | None = None


def approval_status_column() -> Mapped[str]:
    """Kolom `approval_status` denormalisasi (draft|pending|approved|rejected|returned)."""
    return mapped_column(String(16), nullable=False, server_default=text("'draft'"))


def approval_editors_column() -> Mapped[list[UUID]]:
    """Kolom `approval_editors`: pengguna yang mengubah isi sejak terakhir disetujui orang."""
    return mapped_column(ARRAY(Uuid), nullable=False, server_default=text("'{}'::uuid[]"))


_REGISTRY: dict[str, type[BaseRecord]] = {}
_engine_transition: ContextVar[bool] = ContextVar("approval_engine_transition", default=False)
_reopen: ContextVar[bool] = ContextVar("approval_reopen", default=False)
_kept: ContextVar[tuple[Any, ...]] = ContextVar("approval_kept", default=())
_EDITOR_NOTE = object()  # tanda pribadi: satu-satunya UPDATE massal yang boleh (note_file_editors)


class UnguardedDocumentWrite(RuntimeError):
    """Dokumen ber-`__approval__` ditulis lewat jalur yang bisa melewati persetujuan (#311)."""


def spec_of(model: type | object) -> ApprovalSpec | None:
    spec = getattr(model, "__approval__", None)
    return spec if isinstance(spec, ApprovalSpec) else None


def registered_documents() -> Mapping[str, type[BaseRecord]]:
    return dict(_REGISTRY)


def document_name(document_type: str, lang: str) -> str:
    """Nama jenis data dalam `lang`; jenis yang tidak punya nama memakai kodenya."""
    spec = spec_of(_REGISTRY.get(document_type))
    return spec.names[lang == "en"] if spec and spec.names else document_type


def model_for(document_type: str) -> type[BaseRecord] | None:
    return _REGISTRY.get(document_type)


@event.listens_for(BaseRecord, "instrument_class", propagate=True)
def _register_approval_model(mapper: Mapper[Any], class_: type) -> None:
    spec = spec_of(class_)
    if spec is None or "__approval__" not in vars(class_):
        return
    existing = _REGISTRY.get(spec.document_type)
    if existing is not None and existing is not class_:
        raise RuntimeError(f"duplicate approval document_type: {spec.document_type!r}")
    if not hasattr(class_, EDITORS_COLUMN):
        raise RuntimeError(f"{class_.__name__} needs {EDITORS_COLUMN} = approval_editors_column()")
    _REGISTRY[spec.document_type] = class_


def ensure_status_not_written(model: type, values: Mapping[str, Any], *, creating: bool) -> None:
    """`approval_status` milik engine: create hanya nilai awal (`draft`/NULL), update ditolak."""
    spec = spec_of(model)
    if spec is None or spec.status_column not in values or _engine_transition.get():
        return
    if creating and values[spec.status_column] in (None, "draft"):
        return
    raise ApprovalStatusProtected()


@contextmanager
def engine_transition() -> Iterator[None]:
    """Hanya engine approval: izinkan perubahan `approval_status` pada dokumen `pending`."""
    token = _engine_transition.set(True)
    try:
        yield
    finally:
        _engine_transition.reset(token)


@contextmanager
def reopen_on_change() -> Iterator[None]:
    """Perubahan pengguna: dokumen `approved` yang isinya berubah kembali ke `draft`, juga di dalam
    `keep_approval` (konteks terdalam yang menang)."""
    token, kept = _reopen.set(True), _kept.set(())
    try:
        yield
    finally:
        _kept.reset(kept)
        _reopen.reset(token)


@contextmanager
def keep_approval(record: Any) -> Iterator[None]:
    """Kode modul melanjutkan `record` yang `approved` (mis. posting) tanpa menggugurkan
    persetujuannya; dokumen lain tetap dijaga. Jangan meneruskan isian pengguna di dalamnya:
    perubahan apa pun di sesi yang belum di-flush saat masuk (termasuk baris dokumennya) ditolak,
    karena ikut tersimpan di dalam blok ini."""
    if changed_columns(inspect(record)) or _has_unsaved_changes(object_session(record)):
        raise UnguardedDocumentWrite("unsaved changes would skip the approval")
    token = _kept.set((*_kept.get(), record))
    try:
        yield
    finally:
        _kept.reset(token)


def _has_unsaved_changes(session: Session | None) -> bool:
    if session is None:
        return False
    edited = any(session.is_modified(obj) for obj in session.dirty)
    return bool(session.new or session.deleted) or edited


def ensure_not_approval_locked(record: BaseRecord) -> None:
    """Tolak (409) bila dokumen `pending`; no-op untuk model tanpa `__approval__`."""
    spec = spec_of(record)
    if spec is not None and getattr(record, spec.status_column, None) == PENDING:
        raise RecordApprovalPending()


def content_editors(record: BaseRecord) -> set[UUID]:
    """Pembuat dan semua pengubah isi sejak terakhir disetujui: tidak boleh memutuskannya."""
    editors = {*getattr(record, EDITORS_COLUMN), record.created_by}
    return {user for user in editors if user is not None}


def _note_editor(record: BaseRecord) -> None:
    """Tambahkan pelaku ke `approval_editors`; hanya persetujuan final oleh orang yang
    mengosongkannya (engine), bukan persetujuan otomatis tanpa alur."""
    before: Any = getattr(record, EDITORS_COLUMN)  # baris baru: None
    actor = current_user_id()  # None = sistem
    # Ekspresi SQL: pelakunya sudah dicatat di flush ini (dokumen dan barisnya berubah bersama).
    # Diperiksa sebelum dipakai sebagai daftar: nilai kebenaran ekspresi SQL adalah galat.
    if actor is None or isinstance(before, ClauseElement) or actor in (before or []):
        return
    before = before or []
    state = inspect(record)
    if not state.persistent:
        setattr(record, EDITORS_COLUMN, [*before, actor])
        return
    # Ditambahkan ke isi baris SAAT INI, bukan ke daftar yang termuat: `note_file_editors` tidak
    # menaikkan `version`, jadi catatannya bisa muncul setelah baris ini dibaca.
    setattr(record, EDITORS_COLUMN, _with_editor(state.mapper.columns[EDITORS_COLUMN], actor))


def _with_editor(editors: ColumnElement[Any], user: UUID) -> ColumnElement[Any]:
    missing = literal(user) != all_(editors)
    return case((missing, func.array_append(editors, user)), else_=editors)


async def note_file_editors(
    session: AsyncSession, parent_model: str, parent_id: UUID, users: Iterable[UUID | None]
) -> None:
    """Berkas baru di dokumen ikut dinilai penyetuju, jadi pengunggahnya dihitung penyunting (#325).

    UPDATE satu kolom, bukan lewat flush: `version` dan `updated_at` tetap, sehingga form yang
    sedang terbuka tidak bentrok. No-op bila induknya bukan dokumen ber-`__approval__`.
    """
    people = {user for user in users if user is not None}
    for model in _REGISTRY.values():
        if getattr(model, "__attachment_parent__", None) != parent_model:
            continue
        columns = inspect(model).columns
        editors = columns[EDITORS_COLUMN]
        for user in people:
            noted = await session.scalar(
                update(model)
                .where(columns["id"] == parent_id)
                .values({EDITORS_COLUMN: _with_editor(editors, user)})
                .values(updated_at=columns["updated_at"], updated_by=columns["updated_by"])
                .returning(editors)
                .execution_options(synchronize_session=False, approval_note=_EDITOR_NOTE)
            )
            # Objek yang sudah termuat ikut diperbarui, kalau tidak flush berikutnya menimpanya.
            loaded = session.identity_map.get(identity_key(model, parent_id))
            if noted is not None and loaded is not None:
                set_committed_value(loaded, EDITORS_COLUMN, noted)


@dataclass(frozen=True, slots=True)
class FileParent:
    """Dokumen berpersetujuan pemilik lampiran."""

    document_type: str
    table: str
    status: str
    company_id: UUID | None


def document_type_of_files(parent_model: str) -> str | None:
    """Jenis dokumen untuk `parent_model` lampiran; None bila bukan dokumen ber-`__approval__`."""
    for document_type, model in _REGISTRY.items():
        if getattr(model, "__attachment_parent__", None) == parent_model:
            return document_type
    return None


async def file_parent(
    session: AsyncSession, parent_model: str, parent_id: UUID
) -> FileParent | None:
    """Panggil setelah pemeriksa induk "write": dokumennya sudah terkunci, status tak berubah."""
    document_type = document_type_of_files(parent_model)
    if document_type is None:
        return None
    model = _REGISTRY[document_type]
    spec = model.__approval__  # type: ignore[attr-defined]
    columns = inspect(model).columns
    company: ColumnElement[Any] = columns.get(spec.company_column, null())
    query = select(columns[spec.status_column], company).where(columns["id"] == parent_id)
    if (row := (await session.execute(query)).one_or_none()) is None:
        return None
    return FileParent(document_type, inspect(model).local_table.description, row[0], row[1])


def changed_columns(state: Any) -> set[str]:
    return {a.key for a in state.attrs if a.history.has_changes()}


def _content_changed(record: BaseRecord, status: Any) -> None:
    """Isi dokumen berubah: catat penyuntingnya, dan gugurkan persetujuannya bila `approved`."""
    spec = spec_of(record)
    assert spec is not None
    _note_editor(record)
    if status != APPROVED or any(record is kept for kept in _kept.get()):
        return
    if not _reopen.get():
        raise UnguardedDocumentWrite(f"approved {spec.document_type} changed")
    setattr(record, spec.status_column, "draft")


def line_changed(document: BaseRecord, status: str) -> None:
    """Baris `document` berubah (#341): aturannya sama dengan isi dokumennya sendiri. `status` =
    yang tersimpan di database, dibaca setelah barisnya dikunci."""
    spec = spec_of(document)
    assert spec is not None
    if status == PENDING:
        raise RecordApprovalPending()
    if _engine_transition.get() and spec.status_column in changed_columns(inspect(document)):
        raise UnguardedDocumentWrite(f"{spec.document_type} lines changed together with its status")
    _content_changed(document, status)


@event.listens_for(Session, "before_flush")
def _guard_documents(session: Session, flush_context: Any, instances: Any) -> None:
    """Fail-closed: kolom status hanya berubah di `engine_transition()`; `pending` terkunci, dan isi
    `approved` hanya berubah di `reopen_on_change()` atau `keep_approval(record)`."""
    in_engine = _engine_transition.get()
    for obj in session.new:
        spec = spec_of(obj)
        if spec is None or in_engine or not isinstance(obj, BaseRecord):
            continue
        if getattr(obj, spec.status_column, None) not in (None, "draft"):
            raise ApprovalStatusProtected()
        setattr(obj, EDITORS_COLUMN, [])
        _note_editor(obj)
    for obj in session.deleted:
        spec = spec_of(obj)
        if spec is not None and getattr(obj, spec.status_column, None) == PENDING:
            raise RecordApprovalPending()
    for obj in list(session.dirty):
        spec = spec_of(obj)
        if spec is None or not isinstance(obj, BaseRecord) or not session.is_modified(obj):
            continue
        state = inspect(obj)
        changed = changed_columns(state)
        # Atribut kadaluwarsa/tak termuat: status asli tak diketahui -> tolak (fail-closed).
        history = state.attrs[spec.status_column].history
        if changed and not (history.deleted or history.unchanged):
            raise RecordApprovalPending()
        loaded = history.deleted[0] if history.deleted else (history.unchanged or [None])[0]
        # `deleted_at` ada di SYSTEM_COLUMNS tetapi soft delete wajib ditolak juga.
        business = changed - (SYSTEM_COLUMNS - {"deleted_at"}) - {spec.status_column}
        if loaded == PENDING and business:
            raise RecordApprovalPending()  # berlaku juga di dalam engine
        if {EDITORS_COLUMN, spec.status_column} & changed and not in_engine:
            raise ApprovalStatusProtected()
        if spec.status_column in changed and business:  # engine memutuskan isi yang sudah tersimpan
            raise UnguardedDocumentWrite(f"{spec.document_type} changed together with its status")
        if not business - {"deleted_at"}:  # hapus/pulih tidak mengubah isi
            continue
        _content_changed(obj, loaded)


@event.listens_for(Session, "do_orm_execute")
def _refuse_bulk_writes(state: ORMExecuteState) -> None:
    """INSERT/UPDATE/DELETE ORM massal tidak melewati `before_flush`, jadi status tak terperiksa."""
    if not (state.is_insert or state.is_update or state.is_delete):
        return
    if state.execution_options.get("approval_note") is _EDITOR_NOTE:
        return
    mapper = state.bind_mapper
    spec = spec_of(mapper.class_) if mapper is not None else None
    if spec is not None:
        raise UnguardedDocumentWrite(f"bulk write to {spec.document_type}")
