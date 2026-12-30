"""Kuota hitungan paket (ADR 0020 §5): penambahan record tidak boleh melampaui batas paket.

`ensure_capacity(key)` membaca batas lewat port `Entitlements`, mengambil
`pg_advisory_xact_lock('plan-quota:<key>:<tenant>')` (juga untuk batas `None`, agar penambahan yang
sedang berjalan saat paket diturunkan tetap diserialkan), lalu, bila ada batas, menghitung pemakaian
dan menolak bila `current + adding > limit` → 409 `plan.limit_exceeded`. Pemanggil menulis di
transaksi yang sama, jadi dua request paralel tidak bisa sama-sama lolos.

Model ber-`__plan_quota__ = "<kunci>"` dicek otomatis di `TenantRepository.create` dan saat restore
Recycle Bin; hitungannya baris tenant yang belum dihapus (scope data pengguna diabaikan: batas
berlaku untuk seluruh tenant). Kursi `max_users` dicek eksplisit di layanan IAM.

Lapis kedua (#217): setiap `ensure_capacity(key, adding=n)` yang lolos memberi jatah `n` untuk
`key` di transaksi ini (`session.info`). `before_flush` memakai satu jatah untuk setiap baris yang
mulai memakai kuota (baris baru, restore, status member → aktif); tanpa jatah →
`PlanQuotaNotChecked` (galat program, fail closed). `do_orm_execute` menolak INSERT/UPDATE ORM
massal yang bisa menambah pemakaian. Persistensi massal legacy (`bulk_save_objects`) dilarang oleh
`scripts/check_orm_banned_apis.py`; SQL mentah `text()` tetap wajib memanggil `ensure_capacity`.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session, SessionTransaction
from sqlalchemy.sql.elements import BindParameter, ClauseElement

from app.core.plans.service import EntitlementService
from app.core.ports.entitlements import Entitlements
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import PlanLimitExceeded
from app.framework.record import BaseRecord

QUOTA_ATTR = "__plan_quota__"
GUARD_ATTR = "__plan_quota_guard__"
BUDGET_KEY = "plan_quota.budget"  # session.info: kunci batas -> jatah baris yang sudah dicek
SAVEPOINTS_KEY = "plan_quota.savepoints"  # id(savepoint) -> salinan jatah saat savepoint dibuka
QUOTA_LOCK_TIMEOUT = "3s"  # sama dengan kunci IAM & penomoran; 55P03 → 409
# Isolasi transaksi + `lock_timeout` lokal transaksi bila pemanggil belum memasangnya.
_PRECHECK_SQL = sa.text(
    "SELECT current_setting('transaction_isolation') "
    "|| CASE WHEN current_setting('lock_timeout') = '0' "
    "THEN left(set_config('lock_timeout', :t, true), 0) ELSE '' END"
)


async def prepare_quota_lock(session: AsyncSession, what: str = "plan quota") -> None:
    """Syarat sebelum kunci advisory kuota: READ COMMITTED (COUNT sesudah kunci harus melihat commit
    transaksi lain; isolasi lebih tinggi → tolak, fail closed) dan `lock_timeout` lokal transaksi
    3 detik bila pemanggil belum memasangnya (55P03 → 409). Dipakai juga kuota lampiran (#229)."""
    await session.run_sync(lock_precheck, what)


def lock_precheck(session: Session, what: str) -> None:
    """`prepare_quota_lock` untuk kode sinkron, mis. listener `before_flush`."""
    isolation = session.scalar(_PRECHECK_SQL, {"t": QUOTA_LOCK_TIMEOUT})
    if isolation != "read committed":
        raise RuntimeError(f"{what} checks require READ COMMITTED isolation")


def quota_key(model: type) -> str | None:
    key: str | None = getattr(model, QUOTA_ATTR, None)
    return key


class PlanQuotaNotChecked(RuntimeError):
    """Baris yang memakai kuota ditulis tanpa `ensure_capacity` di transaksi yang sama (#217)."""

    def __init__(self, key: str) -> None:
        super().__init__(f"plan quota '{key}' was not checked in this transaction")
        self.key = key


@dataclass(frozen=True)
class QuotaGuard:
    """Kapan satu baris memakai satu unit kuota `key`, dari nilai `columns`-nya.

    `counts` wajib menganggap `None` sebagai terhitung: nilai yang tidak diketahui (kolom tidak
    termuat, ekspresi SQL, tidak di-SET) diganti `None` (fail closed).
    """

    key: str
    columns: tuple[str, ...]
    counts: Callable[[Mapping[str, Any]], bool]


def _live(values: Mapping[str, Any]) -> bool:
    return values["deleted_at"] is None


def quota_guard(model: type) -> QuotaGuard | None:
    """`__plan_quota_guard__` eksplisit (mis. kursi member), atau dari `__plan_quota__`."""
    guard: QuotaGuard | None = getattr(model, GUARD_ATTR, None)
    if guard is not None:
        return guard
    key = quota_key(model)
    return None if key is None else QuotaGuard(key, ("deleted_at",), _live)


def _grant_budget(session: AsyncSession, key: str, adding: int) -> None:
    budget: dict[str, int] = session.info.setdefault(BUDGET_KEY, {})
    budget[key] = budget.get(key, 0) + adding


async def ensure_capacity(
    session: AsyncSession,
    key: str,
    *,
    count: Callable[[], Awaitable[int]],
    adding: int = 1,
    entitlements: Entitlements | None = None,
) -> None:
    limit = await (entitlements or EntitlementService(session)).limit(key)
    tenant_id = await ensure_tenant_bound(session)
    await prepare_quota_lock(session)
    await session.execute(
        sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"plan-quota:{key}:{tenant_id}"},
    )
    if limit is not None:
        # Jatah yang sudah dicek tetapi belum ditulis ikut dihitung (dua cek ≠ dua kursi gratis).
        current = await count() + session.info.get(BUDGET_KEY, {}).get(key, 0)
        if current + adding > limit:
            raise PlanLimitExceeded(key, limit=limit, current=current)
    _grant_budget(session, key, adding)


async def count_live(session: AsyncSession, model: type[BaseRecord]) -> int:
    """Baris tenant konteks yang belum dihapus (tanpa filter scope/company pengguna)."""
    tenant_id = await ensure_tenant_bound(session)
    stmt = sa.select(sa.func.count(model.id)).where(
        model.tenant_id == tenant_id, model.deleted_at.is_(None)
    )
    return int(await session.scalar(stmt) or 0)


async def ensure_record_capacity(session: AsyncSession, model: type[BaseRecord]) -> None:
    """Hook create/restore: no-op untuk model tanpa `__plan_quota__`."""
    key = quota_key(model)
    if key is not None:
        await ensure_capacity(session, key, count=lambda: count_live(session, model))


_UNKNOWN = object()


def _known(value: Any) -> Any:
    return _UNKNOWN if isinstance(value, ClauseElement) else value  # ekspresi SQL: tak diketahui


def _worst(values: Mapping[str, Any]) -> dict[str, Any]:
    return {col: None if v is _UNKNOWN else v for col, v in values.items()}


def _starts_counting(state: Any, guard: QuotaGuard) -> bool:
    """Baris persisten mulai memakai kuota di flush ini? Nilai tak diketahui → fail closed."""
    histories = {col: state.attrs[col].history for col in guard.columns}
    if not any(h.has_changes() for h in histories.values()):
        return False
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    for col, hist in histories.items():
        old = hist.deleted or hist.unchanged
        before[col] = _known(old[0]) if old else _UNKNOWN
        after[col] = _known(state.dict.get(col, _UNKNOWN))
    counted_before = _UNKNOWN not in before.values() and guard.counts(before)
    return guard.counts(_worst(after)) and not counted_before


@event.listens_for(Session, "before_flush")
def _guard_unchecked_quota(session: Session, flush_context: Any, instances: Any) -> None:
    needed: dict[str, int] = {}
    for obj in session.new:
        guard = quota_guard(type(obj))
        if guard is None:
            continue
        # Belum diisi = default kolom (None); ekspresi SQL = tak diketahui → None (fail closed).
        values = {col: _known(inspect(obj).dict.get(col)) for col in guard.columns}
        if guard.counts(_worst(values)):
            needed[guard.key] = needed.get(guard.key, 0) + 1
    for obj in session.dirty:
        guard = quota_guard(type(obj))
        if guard is not None and _starts_counting(inspect(obj), guard):
            needed[guard.key] = needed.get(guard.key, 0) + 1
    if not needed:
        return
    budget: dict[str, int] = session.info.get(BUDGET_KEY, {})
    for key, count in needed.items():
        if budget.get(key, 0) < count:
            raise PlanQuotaNotChecked(key)
    for key, count in needed.items():
        budget[key] -= count


def _set_value(value: Any, params: Any) -> Any:
    if isinstance(value, BindParameter):
        if isinstance(params, Mapping) and value.key in params:
            return _known(params[value.key])
        if value.callable is None and not value.required:
            return _known(value.value)
        return _UNKNOWN
    return _known(value)


def _update_rows(state: ORMExecuteState) -> list[dict[str, Any]]:
    """Nilai SET per baris UPDATE ORM (`.values()`, `ordered_values()`, atau params per PK)."""
    stmt: Any = state.statement
    pairs = list((getattr(stmt, "_values", None) or {}).items())
    pairs += list(getattr(stmt, "_ordered_values", None) or [])
    params = state.parameters
    base = {getattr(k, "key", k): _set_value(v, params) for k, v in pairs}
    # Parameter eksekusi bernama kolom juga menjadi SET (`execute(update(M), {"status": ...})`);
    # kunci lain (nilai bindparam) tidak cocok dengan kolom guard, jadi aman ikut digabung.
    if isinstance(params, Mapping):  # dua tafsir (tanpa/dengan params) diperiksa: fail closed
        return [base, {**base, **{k: _known(v) for k, v in params.items()}}]
    if isinstance(params, list | tuple) and params:  # UPDATE massal per primary key
        return [{**base, **{k: _known(v) for k, v in row.items()}} for row in params]
    return [base]


@event.listens_for(Session, "do_orm_execute")
def _guard_bulk_quota_writes(state: ORMExecuteState) -> None:
    """INSERT/UPDATE ORM massal tidak melewati `before_flush`: INSERT ke model ber-kuota ditolak,
    UPDATE ditolak bila SET-nya bisa membuat baris terhitung (restore, status member → aktif)."""
    if not (state.is_insert or state.is_update):
        return
    mapper = state.bind_mapper
    guard = quota_guard(mapper.class_) if mapper is not None else None
    if guard is None:
        return
    if state.is_insert:
        raise PlanQuotaNotChecked(guard.key)
    for row in _update_rows(state):
        if not any(col in row for col in guard.columns):
            continue
        if guard.counts(_worst({col: row.get(col, _UNKNOWN) for col in guard.columns})):
            raise PlanQuotaNotChecked(guard.key)


@event.listens_for(Session, "after_transaction_create")
def _snapshot_budget(session: Session, transaction: SessionTransaction) -> None:
    if transaction.nested:  # rollback savepoint memulihkan jatah induk, bukan membuangnya
        snapshots = session.info.setdefault(SAVEPOINTS_KEY, {})
        snapshots[id(transaction)] = dict(session.info.get(BUDGET_KEY, {}))


@event.listens_for(Session, "after_transaction_end")
def _drop_budget(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:  # akhir transaksi terluar: kunci advisory ikut lepas
        session.info.pop(BUDGET_KEY, None)
        session.info.pop(SAVEPOINTS_KEY, None)
    # Salinan savepoint yang di-release tidak dibuang di sini: event ini jalan sebelum
    # `after_soft_rollback`, yang masih membutuhkannya. Ukurannya kecil; dibuang di akhir transaksi.


@event.listens_for(Session, "after_soft_rollback")
def _drop_budget_on_rollback(session: Session, previous_transaction: SessionTransaction) -> None:
    # Rollback savepoint: kunci advisory yang diambil di dalamnya ikut lepas dan baris yang
    # ditulisnya batal → kembali ke salinan saat savepoint dibuka. Rollback lain: buang semua.
    # Subtransaksi flush yang gagal diabaikan: savepoint/transaksi luarnya ikut di-rollback nanti.
    if not previous_transaction.nested and previous_transaction.parent is not None:
        return
    snapshot = None
    if previous_transaction.nested:
        snapshot = session.info.get(SAVEPOINTS_KEY, {}).pop(id(previous_transaction), None)
    if snapshot is None:
        session.info.pop(BUDGET_KEY, None)
    else:
        session.info[BUDGET_KEY] = snapshot
