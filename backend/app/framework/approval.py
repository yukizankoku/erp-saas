"""Hook approval Record Framework (ADR 0018 §5): spesifikasi dokumen, registry, dan penjaga kunci.

Model dokumen mendeklarasikan `__approval__ = ApprovalSpec(...)` dan kolom `approval_status`
(`approval_status_column()`). Modul ini tidak mengimpor modul bisnis: engine (`modules.approval`)
membaca registry. Dokumen berstatus `pending` terkunci: `TenantRepository.update/soft_delete`
memanggil `ensure_not_approval_locked`, dan listener `before_flush` menolak UPDATE/soft delete
lewat ORM langsung — kecuali transisi status oleh engine (`engine_transition()`).
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import String, event, inspect, text
from sqlalchemy.orm import Mapped, Mapper, Session, mapped_column

from app.framework.errors import ApprovalStatusProtected, RecordApprovalPending
from app.framework.record import SYSTEM_COLUMNS, BaseRecord

APPROVAL_STATUSES = ("draft", "pending", "approved", "rejected", "returned")
PENDING = "pending"
SUBMITTABLE = ("draft", "returned")  # `rejected` final (ADR 0018 §5)


@dataclass(frozen=True, slots=True)
class ApprovalSpec:
    """`context`: nama field kondisi (`amount`, `branch_id`, ...) -> nama atribut model."""

    document_type: str
    context: Mapping[str, str] = field(default_factory=dict)
    status_column: str = "approval_status"
    company_column: str = "company_id"
    # Templat path relatif untuk tautan notifikasi, mis. "/purchasing/orders/{id}".
    link: str | None = None
    # Atribut yang ditampilkan sebagai nomor/label dokumen di notifikasi (opsional).
    label_column: str | None = None


def approval_status_column() -> Mapped[str]:
    """Kolom `approval_status` denormalisasi (draft|pending|approved|rejected|returned)."""
    return mapped_column(String(16), nullable=False, server_default=text("'draft'"))


_REGISTRY: dict[str, type[BaseRecord]] = {}
_engine_transition: ContextVar[bool] = ContextVar("approval_engine_transition", default=False)


def spec_of(model: type | object) -> ApprovalSpec | None:
    spec = getattr(model, "__approval__", None)
    return spec if isinstance(spec, ApprovalSpec) else None


def registered_documents() -> Mapping[str, type[BaseRecord]]:
    return dict(_REGISTRY)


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


def ensure_not_approval_locked(record: BaseRecord) -> None:
    """Tolak (409) bila dokumen `pending`; no-op untuk model tanpa `__approval__`."""
    spec = spec_of(record)
    if spec is not None and getattr(record, spec.status_column, None) == PENDING:
        raise RecordApprovalPending()


def _changed_columns(state: Any) -> set[str]:
    return {a.key for a in state.attrs if a.history.has_changes()}


@event.listens_for(Session, "before_flush")
def _guard_documents(session: Session, flush_context: Any, instances: Any) -> None:
    """Fail-closed: kolom status hanya berubah di `engine_transition()`; `pending` terkunci."""
    in_engine = _engine_transition.get()
    for obj in session.new:
        spec = spec_of(obj)
        if spec is None or in_engine or not isinstance(obj, BaseRecord):
            continue
        if getattr(obj, spec.status_column, None) not in (None, "draft"):
            raise ApprovalStatusProtected()
    for obj in session.deleted:
        spec = spec_of(obj)
        if spec is not None and getattr(obj, spec.status_column, None) == PENDING:
            raise RecordApprovalPending()
    for obj in list(session.dirty):
        spec = spec_of(obj)
        if spec is None or not isinstance(obj, BaseRecord) or not session.is_modified(obj):
            continue
        state = inspect(obj)
        changed = _changed_columns(state)
        # Atribut kadaluwarsa/tak termuat: status asli tak diketahui -> tolak (fail-closed).
        if spec.status_column in state.unloaded and changed:
            raise RecordApprovalPending()
        history = state.attrs[spec.status_column].history
        loaded = history.deleted[0] if history.deleted else (history.unchanged or [None])[0]
        # `deleted_at` ada di SYSTEM_COLUMNS tetapi soft delete wajib ditolak juga.
        business = changed - (SYSTEM_COLUMNS - {"deleted_at"}) - {spec.status_column}
        if loaded == PENDING and business:
            raise RecordApprovalPending()  # berlaku juga di dalam engine
        if spec.status_column in changed and not in_engine:
            raise ApprovalStatusProtected()
