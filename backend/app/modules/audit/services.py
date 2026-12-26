"""`AuditService`: baca & catat audit (ADR 0010 §6). HTTP API read-only: `controllers.py`.

Pembaca selalu men-scope tenant konteks (lapis 1) di atas RLS (lapis 2). Izin `core.audit.view`
diperiksa lapisan HTTP (`require_permission`); batas company (DataScope + `X-Company-Id`) diterapkan
di sini lewat `visible_company_ids` (fail-closed, ADR 0010 addendum B). Tidak ada metode ubah/hapus.
Retensi paket (CORE-AUD-04, ADR 0020 §8): `visible_since` (dari `retention_cutoff`, lewat port
`Entitlements`) menjadi batas bawah `occurred_at`; wajib diberikan pemanggil agar tak terlupa.
Pagination keyset `(occurred_at, id)` menurun;
kursor buram, tak bermakna lintas tenant (filter tenant tetap berlaku).
"""

import base64
import binascii
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ports.entitlements import Entitlements
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.audit.context import audit_context
from app.framework.audit.models import ACTIONS, AuditLog
from app.framework.audit.recorder import record_event

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
AUTH_ACTIONS = frozenset({"login", "logout", "login_failed"})


class InvalidCursor(ValueError):
    """Kursor rusak (bukan hasil `AuditService`)."""


@dataclass(frozen=True, slots=True)
class AuditFilters:
    actor_user_id: UUID | None = None
    action: str | Sequence[str] | None = None
    entity_type: str | None = None
    entity_id: UUID | None = None
    company_id: UUID | None = None
    # Batas visibilitas (None = tanpa batas; kosong = tak melihat apa pun). Diisi service dari
    # DataScope, bukan dari klien. Baris tanpa company_id hanya lolos bila None.
    company_ids: frozenset[UUID] | None = None
    date_from: datetime | None = None  # inklusif
    date_to: datetime | None = None  # eksklusif


@dataclass(frozen=True, slots=True)
class AuditPage:
    items: Sequence[AuditLog]
    next_cursor: str | None


def encode_cursor(occurred_at: datetime, id: UUID) -> str:
    raw = f"{occurred_at.astimezone(UTC).isoformat()}|{id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


MIN_YEAR, MAX_YEAR = 1970, 9000  # di luar ini asyncpg gagal ("date value out of range")


def in_date_bounds(value: datetime) -> bool:
    return MIN_YEAR <= value.year <= MAX_YEAR


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        ts, _, ident = raw.partition("|")
        when = datetime.fromisoformat(ts)
        if when.tzinfo is None or not in_date_bounds(when.astimezone(UTC)):
            raise ValueError("cursor timestamp out of range")
        return when, UUID(ident)
    except (ValueError, OverflowError, binascii.Error, UnicodeDecodeError) as exc:
        raise InvalidCursor("invalid audit cursor") from exc


def visible_company_ids(scope: DataScope, active_company_id: UUID | None) -> frozenset[UUID] | None:
    """Company yang boleh dilihat di audit; None = seluruh tenant (termasuk event tanpa company).

    Audit tidak punya dimensi cabang/gudang, jadi scope cabang/gudang fail-closed: hanya company
    yang diberi akses penuh (`full_companies`). Company aktif (`X-Company-Id`) mempersempit.
    """
    allowed: frozenset[UUID] | None = None if scope.all else scope.full_companies
    if active_company_id is None:
        return allowed
    if allowed is None or active_company_id in allowed:
        return frozenset({active_company_id})
    return frozenset()


def as_utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


async def retention_cutoff(
    entitlements: Entitlements, *, now: datetime | None = None
) -> datetime | None:
    """Batas bawah `occurred_at` menurut `audit_retention_days` paket efektif (None = tanpa batas).

    Retensi 0 (paket fail-closed) → batas di masa depan jauh: tak ada yang terlihat, tak bergantung
    pada selisih jam aplikasi vs database.
    """
    days = await entitlements.limit("audit_retention_days")
    if days is None:
        return None
    if days <= 0:
        return datetime(MAX_YEAR, 1, 1, tzinfo=UTC)
    now = now or datetime.now(UTC)
    if days >= (now - datetime(MIN_YEAR, 1, 1, tzinfo=UTC)).days:  # override sangat besar
        return None
    return now - timedelta(days=days)


class AuditService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def history(
        self,
        entity_type: str,
        entity_id: UUID,
        *,
        visible_since: datetime | None,
        limit: int = DEFAULT_LIMIT,
        cursor: str | None = None,
        scope: DataScope | None = None,
        active_company_id: UUID | None = None,
    ) -> AuditPage:
        """Riwayat satu record, terbaru dulu (dibatasi `scope` bila diberikan & `visible_since`)."""
        return await self.search(
            AuditFilters(entity_type=entity_type, entity_id=entity_id),
            visible_since=visible_since,
            limit=limit,
            cursor=cursor,
            scope=scope,
            active_company_id=active_company_id,
        )

    async def search(
        self, filters: AuditFilters | None = None, *, visible_since: datetime | None,
        limit: int = DEFAULT_LIMIT, cursor: str | None = None, scope: DataScope | None = None,
        active_company_id: UUID | None = None,
    ) -> AuditPage:  # fmt: skip
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")
        f = filters or AuditFilters()
        company_ids = f.company_ids
        if scope is not None:
            visible = visible_company_ids(scope, active_company_id)
            if visible is not None:
                company_ids = visible if company_ids is None else company_ids & visible
        date_from, date_to = as_utc(f.date_from), as_utc(f.date_to)
        since = as_utc(visible_since)
        if since is not None:  # retensi: `date_from` klien yang lebih tua dipotong diam-diam
            date_from = since if date_from is None else max(date_from, since)
        actions = [f.action] if isinstance(f.action, str) else list(f.action or ())
        unknown = [a for a in actions if a not in ACTIONS]
        if unknown:
            raise ValueError(f"unknown audit action(s): {unknown}")
        tenant_id = await ensure_tenant_bound(self.session)
        stmt = sa.select(AuditLog).where(AuditLog.tenant_id == tenant_id)
        if f.actor_user_id is not None:
            stmt = stmt.where(AuditLog.actor_user_id == f.actor_user_id)
        if actions:
            stmt = stmt.where(AuditLog.action.in_(actions))
        if f.entity_type is not None:
            stmt = stmt.where(AuditLog.entity_type == f.entity_type)
        if f.entity_id is not None:
            stmt = stmt.where(AuditLog.entity_id == f.entity_id)
        if f.company_id is not None:
            stmt = stmt.where(AuditLog.company_id == f.company_id)
        if company_ids is not None:
            if not company_ids:
                return AuditPage(items=[], next_cursor=None)
            stmt = stmt.where(AuditLog.company_id.in_(company_ids))
        if date_from is not None:  # rentang tanggal juga memangkas partisi
            stmt = stmt.where(AuditLog.occurred_at >= date_from)
        if date_to is not None:
            stmt = stmt.where(AuditLog.occurred_at < date_to)
        if cursor is not None:
            ts, last_id = decode_cursor(cursor)
            stmt = stmt.where(sa.tuple_(AuditLog.occurred_at, AuditLog.id) < sa.tuple_(ts, last_id))
        stmt = stmt.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc()).limit(limit + 1)
        rows = list((await self.session.scalars(stmt)).all())
        page = rows[:limit]
        more = len(rows) > limit
        return AuditPage(
            items=page,
            next_cursor=encode_cursor(page[-1].occurred_at, page[-1].id) if more else None,
        )

    async def record_event(
        self,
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
        """Catat event (print/export/import/approve/reject/auth); lihat `recorder.record_event`."""
        return await record_event(
            self.session,
            action,
            entity_type=entity_type,
            entity_id=entity_id,
            company_id=company_id,
            changes=changes,
            details=details,
            actor_user_id=actor_user_id,
            source=source,
        )


async def record_auth_event(
    session: AsyncSession,
    action: str,
    *,
    tenant_id: UUID | None,
    user_id: UUID | None,
    ip: str | None = None,
    user_agent: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> UUID | None:
    """Catat login/logout/login_failed ke `audit_log` HANYA bila tenant diketahui.

    Identitas (`users`) global, jadi login/login_failed terjadi sebelum tenant ada dan tetap hanya
    tercatat di `security_events` (ADR 0010 §5, tidak diduplikasi). Tanpa `tenant_id` → no-op
    (None). Tenant dari klaim `tid` token tertanda; tidak ada pelemahan RLS (konteks dipasang
    eksplisit lalu dilepas).
    """
    if action not in AUTH_ACTIONS:
        raise ValueError(f"not an auth action: {action!r}")
    if tenant_id is None:
        return None
    with (
        tenant_context(tenant_id, user_id=user_id),
        audit_context(actor_user_id=user_id, ip=ip, user_agent=user_agent),
    ):
        return await record_event(
            session,
            action,
            entity_type="users",
            entity_id=user_id,
            details=details,
            actor_user_id=user_id,
        )


__all__ = [
    "AUTH_ACTIONS",
    "AuditFilters",
    "AuditPage",
    "AuditService",
    "InvalidCursor",
    "as_utc",
    "in_date_bounds",
    "record_auth_event",
    "retention_cutoff",
    "visible_company_ids",
]
