"""Tooling platform untuk `tenant_plans` (ADR 0020 §3, §9); dipakai `scripts/plan.py`.

Hanya untuk koneksi owner/platform: `app_runtime` tidak punya hak tulis. Tidak ada rute HTTP.
Perubahan paket dan baris `audit_log` (`plan_change`) berada dalam satu transaksi yang terikat ke
tenant sasaran (RLS tetap berlaku). `audit_log.actor_user_id` bertipe UUID user, jadi aktor
`platform:<operator>` disimpan di `details.actor` dan di `tenant_plans.updated_by`.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.plans.catalog import LIMIT_KEYS, PLAN_CODES, STATUSES
from app.core.plans.models import TenantPlanAssignment
from app.core.plans.service import effective_status
from app.core.tenancy.context import tenant_context
from app.framework.audit.recorder import record_event
from app.modules.org.services import find_tenant_id

_OPERATOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
_DIGITS = re.compile(r"[0-9]{1,18}")
_PLAN = TenantPlanAssignment


class PlanAdminError(Exception):
    """Permintaan ditolak; pesan aman ditampilkan ke operator."""


@dataclass(frozen=True)
class PlanState:
    plan_code: str
    status: str
    trial_ends_at: datetime | None
    purge_after: datetime | None
    overrides: dict[str, Any]
    version: int

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("trial_ends_at", "purge_after"):
            value: datetime | None = data[key]
            data[key] = value.astimezone(UTC).isoformat() if value else None
        data["effective_status"] = effective_status(
            self.status, self.trial_ends_at, datetime.now(UTC)
        )
        return data


@dataclass(frozen=True)
class Change:
    tenant_id: UUID
    before: PlanState | None
    after: PlanState
    changed: bool
    applied: bool


def parse_trial_end(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise PlanAdminError("--trial-ends-at must be an ISO 8601 datetime") from None
    if parsed.utcoffset() is None:
        raise PlanAdminError("--trial-ends-at must include a timezone, e.g. 2027-01-31T17:00+07:00")
    return parsed


def parse_overrides(sets: Sequence[str], unsets: Sequence[str]) -> tuple[dict[str, int], set[str]]:
    """Validasi `key=int` / nama kunci; hanya `LIMIT_KEYS` (`modules` tidak didukung)."""
    values: dict[str, int] = {}
    for item in sets:
        key, separator, raw = item.partition("=")
        if not separator or not _DIGITS.fullmatch(raw):
            raise PlanAdminError(f"--set expects key=<integer >= 0>, got {item!r}")
        if key in values:
            raise PlanAdminError(f"override key {key!r} given twice")
        values[key] = int(raw)
    removed = set(unsets)
    for key in (*values, *removed):
        if key not in LIMIT_KEYS:
            raise PlanAdminError(
                f"unsupported override key {key!r}; allowed: {', '.join(LIMIT_KEYS)}"
            )
    if removed & values.keys():
        raise PlanAdminError("the same key cannot be both set and unset")
    if not values and not removed:
        raise PlanAdminError("nothing to do: use --set and/or --unset")
    return values, removed


async def _resolve(session: AsyncSession, ref: str) -> UUID:
    async with session.begin():
        tenant_id = await find_tenant_id(session, ref)
    if tenant_id is None:
        raise PlanAdminError(f"unknown tenant: {ref!r}")
    return tenant_id


async def _load(session: AsyncSession, tenant_id: UUID, *, lock: bool) -> PlanState | None:
    stmt = sa.select(
        _PLAN.plan_code,
        _PLAN.status,
        _PLAN.trial_ends_at,
        _PLAN.purge_after,
        _PLAN.overrides,
        _PLAN.version,
    ).where(_PLAN.tenant_id == tenant_id)
    if lock:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).one_or_none()
    return None if row is None else PlanState(**row._asdict())


async def show(factory: async_sessionmaker[AsyncSession], ref: str) -> PlanState | None:
    async with factory() as session:
        tenant_id = await _resolve(session, ref)
        async with session.begin():
            return await _load(session, tenant_id, lock=False)


async def _write(
    session: AsyncSession, tenant_id: UUID, actor: str, before: PlanState | None, after: PlanState
) -> None:
    values = asdict(after) | {"updated_by": actor, "updated_at": sa.func.now()}
    if before is None:
        # `platform_start_trial` tidak memakai advisory lock kita: baris bisa muncul bersamaan.
        inserted = await session.execute(
            pg_insert(_PLAN)
            .values(tenant_id=tenant_id, **values)
            .on_conflict_do_nothing()
            .returning(_PLAN.tenant_id)
        )
        if inserted.scalar_one_or_none() is None:
            raise PlanAdminError("plan row was created concurrently; run the command again")
        return
    if before.status != after.status:
        values["status_changed_at"] = sa.func.now()
    await session.execute(sa.update(_PLAN).where(_PLAN.tenant_id == tenant_id).values(**values))


def _audit_changes(before: PlanState | None, after: PlanState) -> dict[str, Any]:
    old: Mapping[str, Any] = before.as_dict() if before else {}
    return {
        key: {"old": old.get(key), "new": value}
        for key, value in after.as_dict().items()
        if key != "effective_status" and (before is None or old.get(key) != value)
    }


async def _change(
    factory: async_sessionmaker[AsyncSession],
    ref: str,
    operator: str,
    apply: bool,
    mutate: Callable[[PlanState | None], PlanState],
) -> Change:
    if not _OPERATOR.fullmatch(operator):
        raise PlanAdminError("--operator: 1-32 characters from A-Z a-z 0-9 . _ -")
    actor = f"platform:{operator}"
    async with factory() as session:
        tenant_id = await _resolve(session, ref)
        with tenant_context(tenant_id):
            async with session.begin():
                allowed = await session.scalar(
                    sa.text(
                        "SELECT has_table_privilege('tenant_plans', 'INSERT') "
                        "AND has_table_privilege('tenant_plans', 'UPDATE')"
                    )
                )
                if not allowed:
                    raise PlanAdminError(
                        "this database role cannot write tenant_plans; use owner credentials"
                    )
                if apply:
                    # Serialisasi antar proses CLI, termasuk saat baris belum ada.
                    await session.execute(
                        sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                        {"k": f"tenant-plan:{tenant_id}"},
                    )
                before = await _load(session, tenant_id, lock=apply)
                after = mutate(before)
                changed = before != after
                if changed:
                    after = replace(after, version=before.version + 1 if before else 1)
                if changed and apply:
                    await _write(session, tenant_id, actor, before, after)
                    await record_event(
                        session,
                        "plan_change",
                        entity_type="tenant_plans",
                        entity_id=tenant_id,
                        changes=_audit_changes(before, after),
                        details={"actor": actor},
                    )
    return Change(tenant_id, before, after, changed, applied=changed and apply)


async def assign(
    factory: async_sessionmaker[AsyncSession],
    ref: str,
    *,
    operator: str,
    plan_code: str,
    status: str,
    trial_ends_at: datetime | None = None,
    apply: bool = False,
) -> Change:
    """Set paket & status; `trial_ends_at` None = pertahankan nilai tersimpan."""
    if plan_code not in PLAN_CODES:
        raise PlanAdminError(f"unknown plan; allowed: {', '.join(PLAN_CODES)}")
    if status not in STATUSES:
        raise PlanAdminError(f"unknown status; allowed: {', '.join(STATUSES)}")
    if trial_ends_at is not None and trial_ends_at.utcoffset() is None:
        raise PlanAdminError("trial end must include a timezone")

    def mutate(before: PlanState | None) -> PlanState:
        ends = trial_ends_at or (before.trial_ends_at if before else None)
        if status == "trial" and ends is None:
            raise PlanAdminError("status 'trial' requires --trial-ends-at")
        # Kembali ke trial/active membatalkan jadwal purge dari job siklus (ADR 0020 §7).
        purge_after = before.purge_after if before else None
        if status in ("trial", "active"):
            purge_after = None
        return PlanState(
            plan_code=plan_code,
            status=status,
            trial_ends_at=ends,
            purge_after=purge_after,
            overrides=before.overrides if before else {},
            version=before.version if before else 1,
        )

    return await _change(factory, ref, operator, apply, mutate)


async def override(
    factory: async_sessionmaker[AsyncSession],
    ref: str,
    *,
    operator: str,
    sets: Sequence[str] = (),
    unsets: Sequence[str] = (),
    apply: bool = False,
) -> Change:
    values, removed = parse_overrides(sets, unsets)

    def mutate(before: PlanState | None) -> PlanState:
        if before is None:
            raise PlanAdminError("tenant has no plan row; run 'assign' first")
        kept = {k: v for k, v in before.overrides.items() if k not in removed}
        return replace(before, overrides=kept | values)

    return await _change(factory, ref, operator, apply, mutate)
