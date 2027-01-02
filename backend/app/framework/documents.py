"""Penjaga isi dokumen: dokumen terposting dan baris-barisnya (ADR 0021 §10, #341).

Dokumen = model ber-`__approval__` atau yang bisa terposting (`recycle.can_be_posted`). Barisnya =
anak di `__recycle_children__`, berapa pun tingkatnya. Baris adalah isi dokumen, jadi menambah,
mengubah, menghapus, atau memulihkannya mengikuti keadaan dokumennya:

- terposting: ditolak (`RecordPostedLocked`), juga untuk kolom dokumennya sendiri, kecuali kolom
  yang disebut `amend_posted(record, ...)`;
- menunggu persetujuan: ditolak (`RecordApprovalPending`);
- `approved`: pilihannya sama dengan isi dokumen (`reopen_on_change`/`keep_approval`), selain itu
  `UnguardedDocumentWrite`;
- selain itu boleh. Pelakunya tercatat sebagai penyunting, dan `version` dokumen naik supaya yang
  mengajukan atau memposting dengan versi lama mendapat 409.

Diperiksa di `before_flush`, jadi perubahan atribut ORM langsung ikut tertangkap. Baris dokumen
dikunci lebih dulu lalu dibaca ulang dari database; bila salinan di sesi sudah basi, penulisnya
mendapat 409. INSERT/UPDATE/DELETE ORM massal ditolak karena tidak melewati flush.
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.orm.attributes import flag_modified, set_committed_value

from app.core.db import Base
from app.core.tenancy.context import current_user_id, require_tenant_id
from app.framework.approval import (
    UnguardedDocumentWrite,
    changed_columns,
    keep_approval,
    line_changed,
    spec_of,
)
from app.framework.audit.recorder import PURGE_INFO_KEY
from app.framework.errors import RecordPostedLocked, RecordReferenceInvalid, VersionConflict
from app.framework.plan_quota import QUOTA_ATTR, lock_precheck
from app.framework.record import SYSTEM_COLUMNS, BaseRecord
from app.framework.recycle import (
    can_be_posted,
    child_tables,
    is_posted,
    moves_together,
    owners_of,
    parents_of,
    record_models,
)
from app.framework.ui_meta import MAX_LINES, LinesUI, lines_of

type Model = type[BaseRecord]
type Key = tuple[Model, UUID]

# Hapus/pulih baris mengubah isi dokumen, dan `delete_batch_id` menentukan yang pulih bersamanya.
_MOVED = frozenset({"deleted_at", "delete_batch_id"})
_NOT_CONTENT = SYSTEM_COLUMNS - _MOVED - {"created_at", "created_by"}
_amended: ContextVar[tuple[tuple[BaseRecord, frozenset[str]], ...]] = ContextVar(
    "documents_amended", default=()
)


def is_document(model: Model) -> bool:
    return spec_of(model) is not None or can_be_posted(model)


def document_owners(model: Model, _seen: frozenset[Model] = frozenset()) -> list[tuple[Model, str]]:
    """(induk, atribut FK) bila `model` adalah baris dokumen, langsung atau lewat baris lain."""
    seen = _seen | {model}
    return [
        (parent, fk)
        for parent, fk in owners_of(model)
        if parent not in seen and (is_document(parent) or document_owners(parent, seen))
    ]


@contextmanager
def amend_posted(record: BaseRecord, *columns: str) -> Iterator[None]:
    """Kode modul menulis hanya `columns` pada dokumen yang sudah terposting, mis. menautkannya ke
    jurnal baliknya. Dokumennya harus tetap terposting, dan barisnya tetap terkunci. Jangan
    meneruskan isian pengguna di dalamnya."""
    unknown = set(columns) - {a.key for a in inspect(type(record)).column_attrs}
    if not columns or unknown or set(columns) & (SYSTEM_COLUMNS | {"id"}):
        raise ValueError(f"amend_posted needs business columns, got {sorted(columns)}")
    if not is_posted(record):
        raise UnguardedDocumentWrite("amend_posted is only for posted documents")
    with keep_approval(record):
        token = _amended.set((*_amended.get(), (record, frozenset(columns))))
        try:
            yield
        finally:
            _amended.reset(token)


def ensure_amendable(record: BaseRecord, columns: Iterable[str]) -> None:
    """Tolak (422) perubahan pada dokumen terposting: dikoreksi lewat jurnal balik, tidak pernah
    diedit. Pengecualian: kolom yang dibuka `amend_posted`."""
    if is_posted(record) and not set(columns) <= _open_columns(record):
        raise RecordPostedLocked()


def _open_columns(record: BaseRecord) -> set[str]:
    return {column for rec, columns in _amended.get() if rec is record for column in columns}


# ------------------------------------------------------------------ membaca keadaan tersimpan


def _locked(session: Session, model: Model, ids: Iterable[UUID]) -> dict[UUID, BaseRecord]:
    """Kunci baris dokumen (urut id; tunggu paling lama 3 detik → 409) dan kembalikan keadaannya di
    database sebagai objek lepas. `key_share`: penulis rujukan (FK) tidak ikut menunggu."""
    lock_precheck(session, "document lock")
    mapper = inspect(model)
    columns = list(mapper.local_table.c)
    rows = session.execute(
        sa.select(*columns)
        .where(
            mapper.local_table.c.id.in_(ids),
            mapper.local_table.c.tenant_id == require_tenant_id(),
        )
        .order_by(mapper.local_table.c.id)
        .with_for_update(key_share=True)
    )
    found: dict[UUID, BaseRecord] = {}
    for row in rows:
        stored = model()
        for column, value in zip(columns, row, strict=True):
            set_committed_value(stored, mapper.get_property_by_column(column).key, value)
        found[stored.id] = stored
    return found


def _documents_of(session: Session, lines: dict[Key, bool], created: set[Key]) -> set[Key]:
    """Semua dokumen di atas `lines` (kunci induk langsung → apakah hanya terhapus/pulih). Baris
    yang bergerak bersama induknya bukan perubahan isi, dan dokumen baru belum punya keadaan."""
    documents: set[Key] = set()
    queue = dict(lines)
    while queue:
        (model, record_id), only_moved = queue.popitem()
        if (model, record_id) in created or (only_moved and moves_together(model, record_id)):
            continue
        if is_document(model):
            documents.add((model, record_id))
        owners = document_owners(model)
        if not owners:
            continue
        columns = inspect(model).columns
        row = session.execute(
            sa.select(*(columns[fk] for _, fk in owners)).where(
                columns["id"] == record_id, columns["tenant_id"] == require_tenant_id()
            )
        ).one_or_none()
        if row is None:
            raise RecordReferenceInvalid()
        for (parent, _), parent_id in zip(owners, row, strict=True):
            if parent_id is not None:
                queue[(parent, parent_id)] = queue.get((parent, parent_id), True) and only_moved
    return documents


def _lock_documents(session: Session, documents: set[Key]) -> dict[Key, BaseRecord]:
    """Urutan tetap (tabel, id) supaya dua transaksi tidak saling menunggu."""
    found: dict[Key, BaseRecord] = {}
    for model in sorted({m for m, _ in documents}, key=lambda m: inspect(m).local_table.name):
        stored = _locked(session, model, [i for m, i in documents if m is model])
        found |= {(model, record_id): record for record_id, record in stored.items()}
    return found


async def lock_documents_of(session: AsyncSession, line: BaseRecord) -> None:
    """Kunci dokumen pemilik `line` sebelum barisnya sendiri dikunci, supaya urutannya sama dengan
    penghapusan dokumen (dokumen dulu, lalu barisnya)."""
    owners = {(p, getattr(line, fk)): False for p, fk in document_owners(type(line))}
    lines = {key: moved for key, moved in owners.items() if key[1] is not None}
    await session.run_sync(lambda s: _lock_documents(s, _documents_of(s, lines, set())))


# ------------------------------------------------------------------ penjaga flush


def _content_changes(obj: BaseRecord) -> set[str]:
    return changed_columns(inspect(obj)) - _NOT_CONTENT


def _stored_id(obj: BaseRecord) -> UUID:
    """Id di database; `obj.id` di memori bisa sudah diganti."""
    identity: UUID = inspect(obj).identity[0]
    return identity


def _guard_posted(session: Session) -> None:
    """Dokumen terposting tidak diubah atau dihapus, juga lewat atribut ORM langsung."""
    edits: dict[Model, dict[UUID, tuple[BaseRecord, set[str] | None]]] = {}
    for obj in session.deleted:
        if isinstance(obj, BaseRecord) and can_be_posted(type(obj)):
            edits.setdefault(type(obj), {})[_stored_id(obj)] = (obj, None)
    for obj in session.dirty:
        if not isinstance(obj, BaseRecord) or not can_be_posted(type(obj)):
            continue
        changes = _content_changes(obj)
        if changes and not (changes <= _MOVED and obj.deleted_at is None):  # pulih: boleh
            edits.setdefault(type(obj), {})[_stored_id(obj)] = (obj, changes)
    for model, records in edits.items():
        for record_id, stored in _locked(session, model, records).items():
            if not is_posted(stored):
                continue
            obj, changed = records[record_id]
            if changed is None or not changed <= _open_columns(obj) or not is_posted(obj):
                raise RecordPostedLocked()


def _changed_lines(session: Session) -> dict[Key, bool]:
    """Induk langsung dari setiap baris yang berubah → apakah barisnya hanya terhapus/pulih."""
    found: dict[Key, bool] = {}
    known: dict[Model, list[tuple[Model, str]]] = {}

    def owners_of_line(line: object) -> list[tuple[Model, str]]:
        if not isinstance(line, BaseRecord):
            return []
        if type(line) not in known:
            known[type(line)] = document_owners(type(line))
        return known[type(line)]

    def note(line: BaseRecord, owners: list[tuple[Model, str]], only_moved: bool) -> None:
        columns = inspect(type(line)).columns
        for parent, fk in owners:
            parent_id = getattr(line, fk)
            if parent_id is None:
                if not columns[fk].nullable:  # mis. diisi lewat relationship(): induk belum dikenal
                    raise UnguardedDocumentWrite(f"{type(line).__name__}.{fk} must be set directly")
                continue
            found[(parent, parent_id)] = found.get((parent, parent_id), True) and only_moved

    for line in session.new:
        if owners := owners_of_line(line):
            note(line, owners, only_moved=False)
    for line in (*session.dirty, *session.deleted):
        if not (owners := owners_of_line(line)):
            continue
        changes = _content_changes(line)
        if changes & {fk for _, fk in owners}:
            raise UnguardedDocumentWrite(f"{type(line).__name__} cannot move to another document")
        if line in session.deleted:
            # Purge Recycle Bin memeriksa sendiri bahwa barisnya bukan lagi isi dokumen.
            if line not in session.info.get(PURGE_INFO_KEY, ()):
                note(line, owners, only_moved=False)
        elif changes:
            note(line, owners, only_moved="deleted_at" in changes and changes <= _MOVED)
    return found


@event.listens_for(Session, "before_flush")
def _guard_content(session: Session, flush_context: Any, instances: Any) -> None:
    _guard_posted(session)
    if not (lines := _changed_lines(session)):
        return
    created = {(type(o), o.id) for o in session.new if isinstance(o, BaseRecord) and o.id}
    documents = _documents_of(session, lines, created)
    stored = _lock_documents(session, documents)
    for key in documents:
        if (before := stored.get(key)) is None:  # tak ada atau tak terlihat: sama dengan galat FK
            raise RecordReferenceInvalid()
        if is_posted(before):
            raise RecordPostedLocked()
        document = session.get_one(*key)
        if document.version != before.version:  # yang dipegang pemanggil bukan isi terbaru
            raise VersionConflict()
        if (spec := spec_of(document)) is not None:
            line_changed(document, getattr(before, spec.status_column))
        # Versi naik walau kolomnya tetap: `updated_at` dan `version` diisi oleh UPDATE-nya.
        document.updated_by = current_user_id()
        flag_modified(document, "updated_by")


@event.listens_for(Session, "do_orm_execute")
def _refuse_bulk_writes(state: ORMExecuteState) -> None:
    if not (state.is_insert or state.is_update or state.is_delete) or state.bind_mapper is None:
        return
    model = state.bind_mapper.class_
    if not issubclass(model, BaseRecord) or spec_of(model) is not None:
        return  # dokumen ber-`__approval__`: `framework.approval`
    if can_be_posted(model) or document_owners(model):
        raise UnguardedDocumentWrite(f"bulk write to {model.__name__}")


# ------------------------------------------------------------------ pemeriksaan startup


def check_documents(models: Iterable[Model] | None = None) -> None:
    """Dipanggil sekali saat startup: gagal keras bila sebuah model membuat penjaga di atas buta."""
    if models is None:
        models = [m for m in record_models().values() if issubclass(m, Base)]
    for model in models:
        name = model.__name__
        ui = getattr(model, "__ui__", None)
        _check_posted_state(model)
        if (spec := lines_of(model)) is not None:
            _check_lines(model, ui, spec)
        owners = document_owners(model)
        if owners and getattr(model, "__attachment_parent__", None) is not None:
            raise ValueError(f"{name}: attach files to the document, not to its lines")
        family = {model, *(parent for parent, _ in owners)}
        if owners and any(
            rel.mapper.class_ in family
            for member in family
            for rel in inspect(member).relationships
        ):
            raise ValueError(f"{name}: no relationship() between a document and its lines")
        update_schema = getattr(ui, "update_schema", None)
        if update_schema and {fk for _, fk in owners} & set(update_schema.model_fields):
            raise ValueError(f"{name}: a line cannot move to another document")
        # FK ke dokumen (atau barisnya) harus jelas: isi dokumen, atau sekadar rujukan. FK wajib ke
        # dokumen yang bisa terposting biasanya sebuah baris, jadi `ref` saja belum cukup.
        declared = {fk for _, fk in owners} | set(getattr(model, "__document_links__", ()))
        refs = {column for column, f in ui.fields.items() if f.ref} if ui else set()
        for parent, fk in parents_of(model):
            lines = bool(document_owners(parent))
            if fk in declared or not (is_document(parent) or lines):
                continue
            required = not inspect(model).columns[fk].nullable
            if fk not in refs or (required and (can_be_posted(parent) or lines)):
                raise ValueError(
                    f"{name}.{fk}: add {name} to {parent.__name__}.__recycle_children__ if it is "
                    f"part of the document, or {fk!r} to __document_links__ if it only refers to it"
                )


def _check_lines(document: Model, ui: Any, spec: LinesUI) -> None:
    """Deklarasi `ModelUI.lines` (ADR 0024): barisnya harus terjaga dan tersimpan satu flush."""
    line = record_models().get(spec.table)
    if line is None or not any(parent is document for parent, _ in owners_of(line)):
        raise ValueError(
            f"{document.__name__}: {spec.table!r} must be listed in __recycle_children__"
        )
    name = line.__name__
    columns = {a.key for a in inspect(line).column_attrs}
    if not is_document(document):
        raise ValueError(f"{document.__name__}: lines need __approval__ or a posted state")
    if "position" not in columns:
        raise ValueError(f"{name}: a document line needs a `position` column")
    # Tanpa relationship(), SQLAlchemy mengurutkan INSERT menurut `modul.NamaKelas`, bukan FK.
    if inspect(line)._sort_key <= inspect(document)._sort_key:
        raise ValueError(f"{name} must sort after {document.__name__} (module and class name)")
    if getattr(line, QUOTA_ATTR, None) is not None:
        raise ValueError(f"{name}: lines do not count against a plan quota")
    if child_tables(line):
        raise ValueError(f"{name}: a declared line cannot have its own child rows")
    written = set(spec.input_schema.model_fields) - {"id"}
    managed = SYSTEM_COLUMNS | {"id", "custom_fields", "company_id", "position"}
    managed |= {fk for _, fk in owners_of(line)}
    if "id" not in spec.input_schema.model_fields or written - (columns - managed):
        raise ValueError(f"{name}: input schema is `id` plus business columns of the line")
    if any(f.read_perm or f.write_perm for f in spec.fields.values()):
        # Hanya metadata yang menyaringnya: jawaban API tetap memuat dan menerima nilainya.
        raise ValueError(f"{name}: read_perm/write_perm are not supported on line fields")
    if not 0 <= spec.min <= spec.max <= MAX_LINES:
        raise ValueError(f"{document.__name__}: lines need 0 <= min <= max <= {MAX_LINES}")
    # Nominal penentu alur persetujuan dihitung server; klien tidak boleh mengecilkannya.
    approval = spec_of(document)
    amount = approval.context.get("amount") if approval else None
    for schema in (ui.create_schema, ui.update_schema):
        if amount and (amount not in ui.computed or (schema and amount in schema.model_fields)):
            raise ValueError(
                f"{document.__name__}.{amount}: the approval amount of a document with lines "
                "must be computed, not written by clients"
            )


def _check_posted_state(model: Model) -> None:
    """Keadaan "terposting" harus terbaca dari baris database saja."""
    name = model.__name__
    hook = getattr(model, "is_posted", None)
    if hook is not None and not callable(hook):
        raise ValueError(f"{name}.is_posted must be a method; use __posted_statuses__ for a column")
    if hook is not None and list(inspect(model).relationships):
        raise ValueError(f"{name}: is_posted() sees columns only, so no relationship() here")
    statuses = getattr(model, "__posted_statuses__", None)
    column = getattr(model, "__posted_column__", "status")
    readable = not isinstance(statuses, str) and column in inspect(model).column_attrs
    if statuses and hook is None and not readable:
        raise ValueError(f"{name}: __posted_statuses__ needs a set and a column {column!r}")
