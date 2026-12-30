"""Perekam audit otomatis + `record_event` (ADR 0010 §2).

Listener `after_flush` pada `Session` (terdaftar saat modul diimpor; `repository` mengimpornya)
menulis satu baris `audit_log` per perubahan `BaseRecord` lewat koneksi sesi yang sama → atomik
dengan perubahan datanya (ikut commit/rollback/savepoint). Memakai `after_flush` (bukan
`before_flush`) agar id UUIDv7 & default server sudah terisi dan history atribut masih tersedia.

Aksi otomatis: INSERT → `create`; UPDATE → `update`, `status_change` bila kolom `status` berubah,
`delete`/`restore` bila `deleted_at` berubah NULL↔terisi; DELETE fisik → `delete`
(`purge` bila ditandai `PURGE_INFO_KEY`, Recycle Bin). `tenant_id`
baris audit = `tenant_id` entitas (RLS `WITH CHECK` menolak bila ≠ konteks transaksi). `company_id`
baris audit = company pemilik record; untuk company itu sendiri = `id`-nya (#287). Kolom noise
(`updated_at`, `updated_by`, `version`, kolom sistem identitas) tidak masuk diff; UPDATE tanpa
perubahan nyata tidak menghasilkan baris. Insert memakai Core `insert()` pada tabel (bukan objek
ORM) sehingga tidak memicu flush/listener lagi dan tak melalui filter ORM.

Model dapat mengatur: `__audit_exclude__` (kolom dihilangkan), `__audit_redact__` (kolom
diredaksi), `__audit_personal__` (data pribadi: diredaksi juga, tetapi tetap bisa diekspor),
`__audit_disabled__ = True` (model tidak diaudit sama sekali).

`custom_fields` dicatat per key: key yang ditandai data pribadi di definisinya, atau bernama
sensitif, tampil `[redacted]` bila berubah dan dihilangkan bila tidak (ADR 0014 §14).
"""

import logging
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import UnmappedInstanceError

from app.core.ids import uuid7
from app.core.tenancy.context import current_user_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.audit.context import get_audit_context, truncate_user_agent
from app.framework.audit.models import ACTIONS, AuditLog
from app.framework.audit.redaction import REDACTED, audit_value, is_sensitive_name, to_jsonable
from app.framework.custom_fields.models import CustomFieldDefinition
from app.framework.record import BaseRecord
from app.framework.scope import company_of

# Tidak masuk diff/snapshot: dikelola framework & terlihat dari kolom baris audit itu sendiri.
NOISE_COLUMNS: frozenset[str] = frozenset(
    {
        *("id", "tenant_id", "created_at", "created_by", "updated_at", "updated_by", "version"),
        "approval_editors",  # aktor perubahannya sudah tercatat di baris audit itu sendiri
    }
)
# `session.info[PURGE_INFO_KEY]`: set instance yang di-hard-delete oleh purge Recycle Bin
# (aksi audit `purge`, bukan `delete`). Diisi `framework.recycle`.
PURGE_INFO_KEY = "audit_purge_instances"
# Key data pribadi yang dibaca sebelum DELETE, dipakai `collect_rows` sesudahnya.
_PERSONAL_INFO_KEY = "audit_personal_keys"
logger = logging.getLogger(__name__)
_AUDIT_TABLE = cast(sa.Table, AuditLog.__table__)
_FIELDS_TABLE = cast(sa.Table, CustomFieldDefinition.__table__)
CUSTOM_FIELDS = "custom_fields"

# Key field kustom yang ditandai data pribadi untuk model sebuah entitas.
PersonalKeys = Callable[[BaseRecord], frozenset[str]]


def _no_personal_keys(_: BaseRecord) -> frozenset[str]:
    return frozenset()


def personal_keys(session: Session) -> PersonalKeys:
    """Pencari key data pribadi, satu query per (tenant, model) dan hanya bila diperlukan.

    Definisi di company mana pun ikut dihitung, juga yang nonaktif atau terhapus: nilainya masih
    tersimpan di record, dan baris audit tidak bisa diperbaiki belakangan.
    """
    cache: dict[tuple[UUID, str], frozenset[str]] = getattr(session, "info", {}).setdefault(
        _PERSONAL_INFO_KEY, {}
    )

    def lookup(entity: BaseRecord) -> frozenset[str]:
        model_key = getattr(type(entity), "__custom_fields_model__", None)
        if model_key is None:
            return frozenset()
        key = (entity.tenant_id, model_key)
        if key not in cache:
            table = _FIELDS_TABLE.c
            stmt = sa.select(table.field_key).where(
                table.tenant_id == entity.tenant_id,
                table.model_key == model_key,
                table.personal.is_(True),
            )
            cache[key] = frozenset(session.connection().scalars(stmt))
        return cache[key]

    return lookup


def _hidden(values: Mapping[str, Any], personal: frozenset[str]) -> frozenset[str]:
    return frozenset(k for k in values if k in personal or is_sensitive_name(k))


def _custom_side(
    values: Mapping[str, Any], hidden: frozenset[str], unchanged: frozenset[str] = frozenset()
) -> Any:
    shown = {k: v for k, v in values.items() if k not in unchanged}
    return to_jsonable({k: REDACTED if k in hidden else v for k, v in shown.items()})


def _model_set(entity: BaseRecord, name: str) -> frozenset[str]:
    return frozenset(getattr(type(entity), name, ()) or ())


def _redacted(entity: BaseRecord) -> frozenset[str]:
    return _model_set(entity, "__audit_redact__") | _model_set(entity, "__audit_personal__")


def _column_keys(entity: BaseRecord) -> list[str]:
    return [a.key for a in inspect(entity).mapper.column_attrs]


def _skip(entity: BaseRecord) -> bool:
    return bool(getattr(type(entity), "__audit_disabled__", False))


def snapshot(entity: BaseRecord, personal: PersonalKeys = _no_personal_keys) -> dict[str, Any]:
    """Nilai kolom non-noise yang terisi (create/delete fisik); field sensitif diredaksi."""
    exclude = _model_set(entity, "__audit_exclude__")
    redact = _redacted(entity)
    state = inspect(entity)
    out: dict[str, Any] = {}
    for key in _column_keys(entity):
        if key in NOISE_COLUMNS or key in exclude or key in state.unloaded:
            continue
        value = getattr(entity, key)
        if value is None or (key == CUSTOM_FIELDS and not value):
            continue
        if key == CUSTOM_FIELDS and key not in redact:
            out[key] = _custom_side(value, _hidden(value, personal(entity)))
            continue
        out[key] = audit_value(key, value, redact=redact)
    return out


def _custom_diff(history: Any, personal: frozenset[str]) -> dict[str, Any] | None:
    """`{"old", "new"}` untuk `custom_fields`, atau None bila tak ada yang berubah.

    Key tersamar yang tidak berubah dihilangkan dari kedua sisi: `[redacted]` di sana hanya berarti
    nilainya berubah, diisi, atau dikosongkan.
    """
    new = dict((history.added[0] if history.added else None) or {})
    if not history.deleted:
        return {"new": _custom_side(new, _hidden(new, personal))}
    old = dict(history.deleted[0] or {})
    if old == new:
        return None
    hidden = _hidden({**old, **new}, personal)
    same = frozenset(k for k in hidden if k in old and k in new and old[k] == new[k])
    return {"old": _custom_side(old, hidden, same), "new": _custom_side(new, hidden, same)}


def diff(
    entity: BaseRecord, personal: PersonalKeys = _no_personal_keys
) -> dict[str, dict[str, Any]]:
    """Hanya kolom yang benar-benar berubah: `{field: {"old": .., "new": ..}}`.

    Nilai lama yang tak termuat (atribut di-set tanpa dimuat dulu) → kunci `old` dihilangkan.
    Field sensitif: `old`/`new` = `[redacted]` (perubahan tercatat, nilainya tidak).
    """
    exclude = _model_set(entity, "__audit_exclude__")
    redact = _redacted(entity)
    state = inspect(entity)
    out: dict[str, dict[str, Any]] = {}
    for key in _column_keys(entity):
        if key in NOISE_COLUMNS or key in exclude:
            continue
        history = state.attrs[key].history
        if not history.has_changes():
            continue
        if key == CUSTOM_FIELDS and key not in redact:
            custom = _custom_diff(history, personal(entity))
            if custom is not None:
                out[key] = custom
            continue
        new = history.added[0] if history.added else None
        entry: dict[str, Any] = {}
        if history.deleted:
            entry["old"] = audit_value(key, history.deleted[0], redact=redact)
        entry["new"] = audit_value(key, new, redact=redact)
        if entry.get("old", object()) == entry["new"] and entry["new"] != REDACTED:
            continue  # di-set ke nilai yang sama
        out[key] = entry
    return out


def _update_action(changes: Mapping[str, Mapping[str, Any]]) -> str:
    deleted = changes.get("deleted_at")
    if deleted is not None:
        if deleted.get("new") is not None and deleted.get("old") is None:
            return "delete"
        if deleted.get("new") is None and deleted.get("old") is not None:
            return "restore"
    if "status" in changes:
        return "status_change"
    return "update"


def _row(
    *,
    tenant_id: UUID,
    action: str,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
    company_id: UUID | None = None,
    changes: Mapping[str, Any] | None = None,
    details: Mapping[str, Any] | None = None,
    actor_user_id: UUID | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    ctx = get_audit_context()
    return {
        "id": uuid7(),
        "tenant_id": tenant_id,
        "actor_user_id": actor_user_id or ctx.actor_user_id or current_user_id(),
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "company_id": company_id,
        "changes": changes,  # sudah JSON-aman & diredaksi (audit_value / to_jsonable)
        "details": details,
        "source": source or ctx.source,
        "ip": ctx.ip,
        "user_agent": truncate_user_agent(ctx.user_agent),
        "request_id": ctx.request_id,
    }


def _entity_row(entity: BaseRecord, action: str, changes: Mapping[str, Any]) -> dict[str, Any]:
    return _row(
        tenant_id=entity.tenant_id,
        action=action,
        entity_type=type(entity).__tablename__,  # type: ignore[attr-defined]
        entity_id=entity.id,
        company_id=company_of(entity, getattr(entity, "company_id", None)),
        changes=changes,
    )


def collect_rows(session: Session) -> list[dict[str, Any]]:
    """Baris audit untuk perubahan `BaseRecord` yang baru di-flush."""
    rows: list[dict[str, Any]] = []
    personal = personal_keys(session)

    def add(entity: object, build: Callable[[BaseRecord], dict[str, Any] | None]) -> None:
        if not isinstance(entity, BaseRecord) or _skip(entity):
            return
        try:
            row = build(entity)
        except UnmappedInstanceError:  # lewati objek bermasalah saja, jangan buang seluruh batch
            logger.warning("audit: skipped unmapped instance %s", type(entity).__name__)
            return
        if row is not None:
            rows.append(row)

    def on_update(entity: BaseRecord) -> dict[str, Any] | None:
        changes = diff(entity, personal)
        return _entity_row(entity, _update_action(changes), changes) if changes else None

    for entity in session.new:
        add(entity, lambda e: _entity_row(e, "create", snapshot(e, personal)))
    for entity in session.dirty:
        add(entity, on_update)
    purged = getattr(session, "info", {}).get(PURGE_INFO_KEY, ())
    for entity in session.deleted:
        add(
            entity,
            lambda e: _entity_row(e, "purge" if e in purged else "delete", snapshot(e, personal)),
        )
    return rows


@event.listens_for(Session, "before_flush")
def _personal_keys_before_delete(session: Session, *_: Any) -> None:
    """Definisi field milik company ikut terhapus oleh DB bersama company-nya (#323). Dibaca
    setelah DELETE, nilai pribadinya akan masuk log audit apa adanya."""
    session.info.pop(_PERSONAL_INFO_KEY, None)
    personal = personal_keys(session)
    for entity in session.deleted:
        if isinstance(entity, BaseRecord) and not _skip(entity):
            personal(entity)


@event.listens_for(Session, "after_flush")
def _audit_after_flush(session: Session, flush_context: Any) -> None:
    rows = collect_rows(session)
    if rows:
        session.connection().execute(sa.insert(_AUDIT_TABLE), rows)


async def record_event(
    session: AsyncSession,
    action: str,
    *,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
    company_id: UUID | None = None,
    changes: Mapping[str, Any] | None = None,
    details: Mapping[str, Any] | None = None,
    actor_user_id: UUID | None = None,
    source: str | None = None,
) -> UUID:
    """Catat event non-CRUD (print/export/import/approve/reject/login/...) di transaksi sesi.

    Wajib dalam `tenant_context` (fail-closed: `TenantContextMissing`). `changes`/`details`
    disaring `redaction` (kunci sensitif → `[redacted]`). Tidak commit; kembalikan id baris.
    """
    if action not in ACTIONS:
        raise ValueError(f"unknown audit action: {action!r}")
    tenant_id = await ensure_tenant_bound(session)
    row = _row(
        tenant_id=tenant_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        company_id=company_id,
        changes=None if changes is None else to_jsonable(changes),
        details=None if details is None else to_jsonable(details),
        actor_user_id=actor_user_id,
        source=source,
    )
    await session.execute(sa.insert(_AUDIT_TABLE), [row])
    return row["id"]  # type: ignore[no-any-return]


async def recent_events(
    session: AsyncSession, action: str, actor_user_id: UUID, window: timedelta
) -> int:
    """Jumlah event `action` pengguna itu di tenant aktif dalam `window` terakhir (batas laju)."""
    tenant_id = await ensure_tenant_bound(session)
    count = await session.scalar(
        sa.select(sa.func.count())
        .select_from(_AUDIT_TABLE)
        .where(
            _AUDIT_TABLE.c.tenant_id == tenant_id,
            _AUDIT_TABLE.c.actor_user_id == actor_user_id,
            _AUDIT_TABLE.c.action == action,
            _AUDIT_TABLE.c.occurred_at > sa.func.now() - window,
        )
    )
    return count or 0


__all__ = [
    "NOISE_COLUMNS",
    "collect_rows",
    "diff",
    "recent_events",
    "record_event",
    "snapshot",
]
