"""Service IAM minimal tanpa API (bagian A; API & pengaman bagian B). ADR 0008 §9.

Setiap perubahan ditulis ke `security_events` (append-only) di transaksi yang sama; `tenant_id`
ada di `details` (tabel global tidak punya kolom tenant). `user_id` = aktor. Dipanggil dalam
`tenant_context`; service tidak commit (transaksi milik pemanggil).
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.iam.registry import registry
from app.core.tenancy.context import require_tenant_id
from app.core.tenancy.scope import DataScope
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import (
    LastOwnerRequired,
    PermissionDenied,
    RecordNotFound,
    RecordReferenceInvalid,
    RoleInUse,
    RoleNameConflict,
    VersionConflict,
)
from app.framework.plan_quota import ensure_capacity
from app.framework.repository import Page, TenantRepository
from app.modules.auth.models import SecurityEvent, User
from app.modules.iam.models import (
    INVITED,
    MEMBERSHIP_STATUSES,
    SEAT_STATUSES,
    Membership,
    MembershipRole,
    MembershipScope,
    Role,
)
from app.modules.iam.role_usage import used_by_modules
from app.modules.iam.templates import TEMPLATES
from app.modules.org.services import org_units_exist

MAX_LIST = 200
_TENANTS = sa.table("tenants", sa.column("id"), sa.column("status"))
ROLE_CREATE, ROLE_EDIT, ROLE_DELETE = "iam.role.create", "iam.role.edit", "iam.role.delete"
MEMBER_VIEW, MEMBER_EDIT = "iam.member.view", "iam.member.edit"
MEMBER_CREATE = "iam.member.create"
RESERVED_TEMPLATE_KEYS = frozenset(t.key for t in TEMPLATES)


class MembershipRepository(TenantRepository[Membership]):
    model = Membership

    async def touch(self, membership: Membership) -> None:
        """Naikkan `version` tanpa mengubah kolom lain: `If-Match` member juga mencakup role dan
        scope-nya (tabel anak). `updated_at` bukan kolom audit: tidak ada baris audit kosong."""
        cast(Any, membership).updated_at = sa.func.now()
        await self._flush()


class RoleRepository(TenantRepository[Role]):
    model = Role

    async def templates(self) -> dict[str, Role]:
        """Role template yang sudah terpasang, per `template_key`."""
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(Role.template_key.is_not(None))
        return {
            r.template_key: r for r in (await self.session.scalars(stmt)).all() if r.template_key
        }

    async def list_by_name(self, *, page: int, page_size: int) -> Page[Role]:
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .order_by(sa.func.lower(Role.name), Role.id)
            .offset((page - 1) * page_size)
            .limit(page_size + 1)
        )
        rows = (await self.session.scalars(stmt)).all()
        return Page(rows[:page_size], page, page_size, has_more=len(rows) > page_size)


class MembershipRoleRepository(TenantRepository[MembershipRole]):
    model = MembershipRole

    async def for_membership(self, membership_id: UUID) -> list[MembershipRole]:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(MembershipRole.membership_id == membership_id)
        return list((await self.session.scalars(stmt)).all())


class MembershipScopeRepository(TenantRepository[MembershipScope]):
    model = MembershipScope

    async def for_membership(self, membership_id: UUID) -> list[MembershipScope]:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(MembershipScope.membership_id == membership_id)
        return list((await self.session.scalars(stmt)).all())


@dataclass(frozen=True, slots=True)
class ScopeSpec:
    """Satu target scope: company (seluruhnya), atau satu cabang, atau satu gudang."""

    company_id: UUID
    branch_id: UUID | None = None
    warehouse_id: UUID | None = None

    def as_json(self) -> list[str | None]:
        return [str(x) if x is not None else None for x in self.key()]

    def key(self) -> tuple[UUID, UUID | None, UUID | None]:
        return (self.company_id, self.branch_id, self.warehouse_id)


def audit(
    session: AsyncSession, event_type: str, actor_id: UUID | None, details: dict[str, Any]
) -> None:
    """Tulis `security_events` (transaksi pemanggil); `tenant_id` konteks selalu ikut."""
    session.add(
        SecurityEvent(
            event_type=event_type,
            user_id=actor_id,
            details={"tenant_id": str(require_tenant_id()), **details},
        )
    )


def _ids(values: Iterable[UUID]) -> list[str]:
    return sorted(str(v) for v in values)


async def create_membership(
    session: AsyncSession,
    *,
    user_id: UUID | None,
    scope_all: bool = False,
    role_ids: Iterable[UUID] = (),
    actor_id: UUID | None = None,
) -> Membership:
    """Keanggotaan aktif, atau `invited` bila `user_id` kosong (`invitations.py`). Audit oleh
    pemanggil.

    `actor_id` (jalur undangan, #65) menjalankan guard §9 yang sama dengan `assign_roles`: role
    Owner hanya oleh Owner, permission ⊆ milik aktor, dan `scope_all` hanya oleh aktor ber-scope
    penuh. `None` = kode sistem (provisioning/seed)."""
    role_ids = list(dict.fromkeys(role_ids))  # generator hanya bisa dibaca sekali
    await _serialize_authz_changes(session)
    await _ensure_roles_exist(session, role_ids)
    if actor_id is not None:
        if role_ids:
            if (
                await _owner_role_ids(session, role_ids)
                and not (await _actor_permissions(session, actor_id))[0]
            ):
                raise PermissionDenied()
            await _guard_within_actor(session, actor_id, await _role_permissions(session, role_ids))
        await _guard_scope_within_actor(session, actor_id, scope_all=scope_all, rows=())
    await _ensure_seat(session)
    membership = await MembershipRepository(session).create(
        {
            "user_id": user_id,
            "status": INVITED if user_id is None else "active",
            "scope_all": scope_all,
        }
    )
    for role_id in role_ids:
        await MembershipRoleRepository(session).create(
            {"membership_id": membership.id, "role_id": role_id}
        )
    return membership


async def _ensure_seat(session: AsyncSession) -> None:
    """Kursi `max_users` paket (ADR 0020 §5): member baru atau diaktifkan ulang = +1 kursi.
    Dipanggil setelah guard (penolak tanpa hak tidak melihat batas paket) dan setelah kunci
    `_serialize_authz_changes` (urutan kunci: authz → plan-quota)."""
    await ensure_capacity(session, "max_users", count=lambda: count_active_members(session))


async def count_active_members(session: AsyncSession) -> int:
    """Kursi terpakai tenant konteks (ADR 0020 §5). Publik.

    Dihitung: membership belum dihapus berstatus `active` atau `invited` (`SEAT_STATUSES`).
    Undangan memegang kursinya sampai diterima atau dicabut, juga setelah kedaluwarsa. `inactive`
    (suspend) tidak dihitung (Keputusan PO 7).
    """
    tenant_id = await ensure_tenant_bound(session)
    stmt = sa.select(sa.func.count(Membership.id)).where(
        Membership.tenant_id == tenant_id,
        Membership.deleted_at.is_(None),
        Membership.status.in_(SEAT_STATUSES),
    )
    return int((await session.execute(stmt)).scalar_one())


def _active_member(tenant_id: UUID) -> list[sa.ColumnElement[bool]]:
    return [
        Membership.tenant_id == tenant_id,
        Membership.deleted_at.is_(None),
        Membership.status == "active",
        User.is_active.is_(True),
    ]


async def active_member_ids(session: AsyncSession, user_ids: Iterable[UUID]) -> set[UUID]:
    """Yang mana dari `user_ids` berstatus member aktif (akun aktif) di tenant konteks. Publik."""
    ids = list(dict.fromkeys(user_ids))
    if not ids:
        return set()
    tenant_id = await ensure_tenant_bound(session)
    stmt = (
        sa.select(Membership.user_id)
        .join(User, User.id == Membership.user_id)
        .where(*_active_member(tenant_id), Membership.user_id.in_(ids))
    )
    return set(await session.scalars(stmt))


async def proven_member_email(session: AsyncSession, user_id: UUID) -> str | None:
    """Alamat member aktif tenant konteks, hanya bila terbukti miliknya (#372). Publik.

    `None` juga untuk akun dari tautan undangan salinan: alamatnya mungkin milik orang lain yang
    tidak pernah mendaftar. Jangan mengirim email berisi teks tenant ke alamat dari jalur lain.
    """
    tenant_id = await ensure_tenant_bound(session)
    email: str | None = await session.scalar(
        sa.select(User.email)
        .join(Membership, Membership.user_id == User.id)
        .where(
            *_active_member(tenant_id),
            Membership.user_id == user_id,
            User.email_verified_at.is_not(None),
        )
    )
    return email


async def member_display_names(session: AsyncSession, user_ids: Iterable[UUID]) -> dict[UUID, str]:
    """`user_id -> nama lengkap` untuk member tenant konteks (API publik; notifikasi/approval)."""
    ids = list(dict.fromkeys(user_ids))
    if not ids:
        return {}
    tenant_id = await ensure_tenant_bound(session)
    stmt = (
        sa.select(Membership.user_id, User.full_name)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.deleted_at.is_(None),
            Membership.user_id.in_(ids),
        )
    )
    return {row.user_id: row.full_name for row in await session.execute(stmt)}


def _scope_access_clause(
    company_id: UUID | None, branch_id: UUID | None, warehouse_id: UUID | None
) -> list[sa.ColumnElement[bool]]:
    """Syarat akses data (ADR 0008 §6): `scope_all`, company penuh, atau cabang/gudang barisnya.

    `company_id=None` = dokumen tanpa dimensi company (tanpa pembatasan scope).
    """
    if company_id is None:
        return []

    def has_row(*criteria: sa.ColumnElement[bool]) -> sa.ColumnElement[bool]:
        return (
            sa.select(sa.literal(1))
            .where(
                MembershipScope.tenant_id == Membership.tenant_id,
                MembershipScope.membership_id == Membership.id,
                MembershipScope.company_id == company_id,
                MembershipScope.deleted_at.is_(None),
                *criteria,
            )
            .exists()
        )

    options: list[sa.ColumnElement[bool]] = [
        Membership.scope_all.is_(True),
        has_row(MembershipScope.branch_id.is_(None), MembershipScope.warehouse_id.is_(None)),
    ]
    if branch_id is not None:
        options.append(has_row(MembershipScope.branch_id == branch_id))
    if warehouse_id is not None:
        options.append(has_row(MembershipScope.warehouse_id == warehouse_id))
    return [sa.or_(*options)]


def _active_role_holders(tenant_id: UUID, *criteria: sa.ColumnElement[bool]) -> sa.Select[UUID]:
    """`user_id` member AKTIF pemegang role yang belum dihapus dan memenuhi `criteria`."""
    return (
        sa.select(User.id)
        .select_from(Membership)
        .join(
            MembershipRole,
            sa.and_(
                MembershipRole.tenant_id == Membership.tenant_id,
                MembershipRole.membership_id == Membership.id,
            ),
        )
        .join(
            Role,
            sa.and_(Role.tenant_id == MembershipRole.tenant_id, Role.id == MembershipRole.role_id),
        )
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.deleted_at.is_(None),
            Membership.status == "active",
            MembershipRole.deleted_at.is_(None),
            Role.deleted_at.is_(None),
            User.is_active.is_(True),
            *criteria,
        )
    )


async def members_with_permission(session: AsyncSession, code: str) -> set[UUID]:
    """`user_id` member AKTIF tenant aktif yang memegang `code` (Owner selalu), scope apa pun.

    API publik untuk penerima notifikasi tingkat tenant; bukan pengganti `require_permission`.
    """
    tenant_id = await ensure_tenant_bound(session)
    holds = sa.or_(Role.grants_all.is_(True), Role.permissions.contains([code]))
    # Tenant yang ditangguhkan: tak seorang pun bisa masuk (sama dengan `access._load_grant`).
    active = sa.exists().where(_TENANTS.c.id == Membership.tenant_id, _TENANTS.c.status == "active")
    return set((await session.scalars(_active_role_holders(tenant_id, holds, active))).all())


async def members_with_role(
    session: AsyncSession,
    role_id: UUID,
    *,
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    warehouse_id: UUID | None = None,
) -> set[UUID]:
    """`user_id` member AKTIF pemegang role `role_id` kini (opsional: punya akses `company_id`).

    API publik untuk modul lain (mis. approval): role terhapus / member nonaktif tidak muncul.
    """
    tenant_id = await ensure_tenant_bound(session)
    stmt = _active_role_holders(
        tenant_id, Role.id == role_id, *_scope_access_clause(company_id, branch_id, warehouse_id)
    )
    return set((await session.scalars(stmt)).all())


async def lock_active_roles(session: AsyncSession, role_ids: Iterable[UUID]) -> set[UUID]:
    """Role di `role_ids` yang ada dan belum dihapus di tenant konteks (API publik).

    Untuk modul yang akan menyimpan rujukan ke role: baris dikunci `FOR KEY SHARE`, jadi
    `delete_role` (`FOR UPDATE`) menunggu transaksi ini lalu melihat rujukannya, dan sebaliknya
    pemanggil yang menunggu penghapusan tidak lagi menerima role itu (#271)."""
    ids = set(role_ids)
    if not ids:
        return set()
    tenant_id = await ensure_tenant_bound(session)
    stmt = (
        sa.select(Role.id)
        .where(Role.tenant_id == tenant_id, Role.id.in_(ids), Role.deleted_at.is_(None))
        .order_by(Role.id)
        .with_for_update(read=True, key_share=True)
    )
    return set((await session.scalars(stmt)).all())


async def active_user_of_membership(
    session: AsyncSession,
    membership_id: UUID,
    *,
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    warehouse_id: UUID | None = None,
) -> UUID | None:
    """`user_id` bila membership itu aktif (dan punya akses `company_id`), selain itu `None`."""
    tenant_id = await ensure_tenant_bound(session)
    stmt = (
        sa.select(Membership.user_id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.id == membership_id,
            Membership.deleted_at.is_(None),
            Membership.status == "active",
            User.is_active.is_(True),
            *_scope_access_clause(company_id, branch_id, warehouse_id),
        )
    )
    return await session.scalar(stmt)


# ------------------------------------------------------------------------------- guard (§9)
# Pelanggaran → 403 `permission.denied` (tanpa rincian). `actor_id=None` = kode sistem
# (provisioning/migrasi), yang tidak terkena guard "diri sendiri" / "hanya Owner".
async def _active_owner_membership_ids(session: AsyncSession) -> set[UUID]:
    await ensure_tenant_bound(session)
    stmt = (
        sa.select(Membership.id)
        .join(MembershipRole, MembershipRole.membership_id == Membership.id)
        .join(Role, Role.id == MembershipRole.role_id)
        .where(
            Membership.status == "active",
            Membership.deleted_at.is_(None),
            MembershipRole.deleted_at.is_(None),
            Role.deleted_at.is_(None),
            Role.grants_all.is_(True),
        )
    )
    return set((await session.scalars(stmt)).all())


async def _is_owner_membership(session: AsyncSession, membership_id: UUID) -> bool:
    """Member ber-role Owner (grants_all), apa pun statusnya (Owner nonaktif pun dilindungi)."""
    await ensure_tenant_bound(session)
    stmt = (
        sa.select(sa.func.count())
        .select_from(MembershipRole)
        .join(Role, Role.id == MembershipRole.role_id)
        .where(
            MembershipRole.membership_id == membership_id,
            MembershipRole.deleted_at.is_(None),
            Role.deleted_at.is_(None),
            Role.grants_all.is_(True),
        )
    )
    return bool(await session.scalar(stmt))


async def _guard_owner_target(
    session: AsyncSession, actor_id: UUID | None, membership_id: UUID
) -> None:
    """Target Owner hanya oleh Owner; non-Owner hanya untuk member berizin ⊆ miliknya."""
    if actor_id is None:
        return
    is_owner, _ = await _actor_permissions(session, actor_id)  # selalu kunci FOR SHARE
    if is_owner:
        return
    if await _is_owner_membership(session, membership_id):
        raise PermissionDenied()
    # Non-Owner tidak boleh mengubah status member yang berizin lebih banyak (anti-eskalasi).
    roles = await MembershipRoleRepository(session).for_membership(membership_id)
    await _guard_within_actor(
        session, actor_id, await _role_permissions(session, [r.role_id for r in roles])
    )


async def _owner_role_ids(session: AsyncSession, role_ids: Iterable[UUID]) -> set[UUID]:
    ids = set(role_ids)
    if not ids:
        return set()
    await ensure_tenant_bound(session)
    stmt = sa.select(Role.id).where(
        Role.id.in_(ids), Role.grants_all.is_(True), Role.deleted_at.is_(None)
    )
    return set((await session.scalars(stmt)).all())


async def _guard_not_last_owner(session: AsyncSession, membership_id: UUID) -> None:
    owners = await _active_owner_membership_ids(session)
    if owners == {membership_id}:
        raise LastOwnerRequired()  # tenant tidak boleh kehilangan Owner aktif terakhir (409)


def _guard_not_self(membership: Membership, actor_id: UUID | None) -> None:
    if actor_id is not None and membership.user_id == actor_id:
        raise PermissionDenied()  # tidak boleh mengubah role/scope diri sendiri


async def _actor_permissions(session: AsyncSession, actor_id: UUID) -> tuple[bool, set[str]]:
    """(Owner?, gabungan permission) dari role aktif aktor di tenant aktif.

    Baris membership, penugasan role & role aktor dikunci `FOR SHARE` (sampai transaksi berakhir):
    pencabutan bersamaan (UPDATE) menunggu transaksi ini, sehingga permission yang dihitung tidak
    basi saat dipakai memberi hak (TOCTOU, ADR 0008 §9). User yang dinonaktifkan platform selama
    request menunggu kunci tenant tidak memegang izin apa pun (#260); barisnya tidak dikunci."""
    await ensure_tenant_bound(session)
    stmt = (
        sa.select(Role.permissions, Role.grants_all)
        .join(MembershipRole, MembershipRole.role_id == Role.id)
        .join(Membership, Membership.id == MembershipRole.membership_id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.user_id == actor_id,
            User.is_active,
            Membership.status == "active",
            Membership.deleted_at.is_(None),
            MembershipRole.deleted_at.is_(None),
            Role.deleted_at.is_(None),
        )
        .with_for_update(read=True, of=(Membership, MembershipRole, Role))
    )
    rows = (await session.execute(stmt)).all()
    held: set[str] = set()
    for permissions, grants_all in rows:
        if grants_all:
            return True, held
        held.update(permissions)
    return False, held


AUTHZ_LOCK_TIMEOUT = "3s"  # sama dengan kunci konfigurasi penomoran (ADR 0011)


async def _serialize_authz_changes(session: AsyncSession) -> None:
    """Satu perubahan otorisasi IAM per tenant pada satu waktu (advisory lock transaksi, #201).

    Guard §9 membaca izin role yang diberikan dan pemegang role tanpa kunci baris; tanpa
    serialisasi, "beri role R ke member di luar scope" dan "tambah izin ke R" yang berjalan
    bersamaan masing-masing lolos guard-nya lalu sama-sama commit. Dengan kunci ini transaksi
    kedua membaca hasil transaksi pertama (READ COMMITTED, setelah kunci didapat). Diambil
    SEBELUM kunci baris mana pun (target/aktor) sehingga tidak menambah urutan kunci baru; berulang
    dalam transaksi yang sama aman (reentrant).

    Bergantung pada READ COMMITTED (snapshot per statement): pada isolasi lebih tinggi snapshot
    sudah diambil sebelum kunci sehingga guard bisa membaca data lama — ditolak (fail closed).
    Tanpa `lock_timeout` dari pemanggil, tunggu dibatasi `AUTHZ_LOCK_TIMEOUT` (55P03 → 409)."""
    tenant_id = await ensure_tenant_bound(session)
    isolation = await session.scalar(
        sa.text(
            "SELECT current_setting('transaction_isolation') "
            "|| CASE WHEN current_setting('lock_timeout') = '0' "
            "THEN left(set_config('lock_timeout', :t, true), 0) ELSE '' END"
        ),
        {"t": AUTHZ_LOCK_TIMEOUT},
    )
    if isolation != "read committed":
        raise RuntimeError("IAM authorization changes require READ COMMITTED isolation")
    await session.execute(
        sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"iam_authz:{tenant_id}"},
    )


async def _lock_target(
    session: AsyncSession, model: type[Membership] | type[Role], id: UUID, *, deleting: bool = False
) -> None:
    """Kunci baris target SEBELUM guard aktor (urutan lock: target → aktor), agar dua aktor
    yang mengubah target sama tidak saling menunggu setelah masing-masing memegang `FOR SHARE`.
    `FOR NO KEY UPDATE`: tidak menunggu transaksi yang hanya merujuk baris ini (`FOR KEY SHARE`,
    mis. pengajuan dokumen, #271); penghapusan (`deleting`, `FOR UPDATE`) harus menunggunya.
    Memuat ulang entitas di identity map (`populate_existing`): `get` sesudahnya melihat baris
    yang terkunci, bukan salinan lama yang dimuat lebih awal di transaksi yang sama."""
    await ensure_tenant_bound(session)
    await session.execute(
        sa.select(model)
        .where(model.id == id)
        .with_for_update(key_share=not deleting)
        .execution_options(populate_existing=True)
    )


async def _guard_within_actor(
    session: AsyncSession, actor_id: UUID | None, codes: Iterable[str]
) -> None:
    """Aktor non-Owner hanya boleh memberi permission yang ia pegang sendiri (keputusan PO
    4 Des 2026, ADR 0008 §9) — mencegah eskalasi hak lewat role.

    Daftar kosong tidak berarti lolos: aktor tetap harus user aktif ber-membership aktif (#260)."""
    if actor_id is None:
        return
    wanted = set(codes)
    is_owner, held = await _actor_permissions(session, actor_id)
    if is_owner:
        return
    if not wanted <= held:
        raise PermissionDenied()
    if not held:  # memegang izin sudah membuktikan keanggotaan aktif; tanpa izin, cek langsung
        await _actor_scope(session, actor_id)


ScopeRow = tuple[UUID, UUID | None, UUID | None]  # (company_id, branch_id, warehouse_id)


async def _actor_scope(session: AsyncSession, actor_id: UUID) -> DataScope:
    """Scope data membership AKTIF aktor di tenant konteks. Aktor non-Owner tanpa membership aktif
    atau yang usernya dinonaktifkan ditolak (bukan dianggap scope kosong; #194, #260).

    Baris membership & scope dikunci `FOR SHARE` seperti `_actor_permissions` (TOCTOU, §9)."""
    tenant_id = await ensure_tenant_bound(session)
    member = (
        await session.execute(
            sa.select(Membership.id, Membership.scope_all)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.tenant_id == tenant_id,  # eksplisit, tidak hanya bergantung RLS
                Membership.user_id == actor_id,
                User.is_active,
                Membership.status == "active",
                Membership.deleted_at.is_(None),
            )
            .with_for_update(read=True, of=Membership)
        )
    ).one_or_none()
    if member is None:
        raise PermissionDenied()
    rows = (
        await session.execute(
            sa.select(
                MembershipScope.company_id, MembershipScope.branch_id, MembershipScope.warehouse_id
            )
            .where(
                MembershipScope.tenant_id == tenant_id,
                MembershipScope.membership_id == member.id,
                MembershipScope.deleted_at.is_(None),
            )
            .with_for_update(read=True)
        )
    ).all()
    return DataScope.from_rows(
        [(r.company_id, r.branch_id, r.warehouse_id) for r in rows], scope_all=member.scope_all
    )


def _row_within(actor: DataScope, row: ScopeRow) -> bool:
    """Baris scope target tercakup aktor: company penuh aktor, atau cabang/gudang yang sama persis.

    Semantik sama dengan `DataScope.from_rows`: baris ber-cabang = cabang; tanpa cabang = gudang."""
    company_id, branch_id, warehouse_id = row
    if actor.all or company_id in actor.full_companies:
        return True
    if branch_id is not None:
        return branch_id in actor.branch_ids
    if warehouse_id is not None:
        return warehouse_id in actor.warehouse_ids
    return False  # target company penuh, aktor hanya cabang/gudang di company itu


async def _guard_scope_within_actor(
    session: AsyncSession, actor_id: UUID | None, *, scope_all: bool, rows: Iterable[ScopeRow]
) -> None:
    """Aktor non-Owner hanya memberi akses di dalam scope datanya sendiri (#72 butir 4, keputusan
    PO 26 Des 2026, ADR 0008 §9): `scope_all` target hanya oleh aktor `scope_all`, dan setiap baris
    scope target harus tercakup scope aktor."""
    actor = await _limiting_scope(session, actor_id)
    if actor is not None:
        _check_within(actor, scope_all=scope_all, rows=rows)


async def _guard_target_within_actor(
    session: AsyncSession, actor_id: UUID | None, membership: Membership
) -> None:
    """Mengubah member (menambah ATAU mengurangi akses, status) hanya bila seluruh scope target
    SAAT INI ⊆ scope aktor (#194, keputusan PO 26 Des 2026): target `scope_all` hanya oleh Owner
    atau aktor `scope_all`."""
    actor = await _limiting_scope(session, actor_id)
    if actor is not None:
        rows = await _member_scope_rows(session, membership.id)
        _check_within(actor, scope_all=membership.scope_all, rows=rows)


async def _limiting_scope(session: AsyncSession, actor_id: UUID | None) -> DataScope | None:
    """Scope yang membatasi aktor; `None` = tidak dibatasi (sistem, Owner, atau `scope_all`)."""
    if actor_id is None:
        return None
    is_owner, _ = await _actor_permissions(session, actor_id)  # kunci FOR SHARE, urutan sama
    if is_owner:
        return None
    actor = await _actor_scope(session, actor_id)
    return None if actor.all else actor


def _check_within(actor: DataScope, *, scope_all: bool, rows: Iterable[ScopeRow]) -> None:
    if scope_all or not all(_row_within(actor, row) for row in rows):
        raise PermissionDenied()


async def _guard_role_holders_within_actor(
    session: AsyncSession, actor_id: UUID | None, role_id: UUID
) -> None:
    """Mengubah permission role = mengubah hak semua pemegangnya (aktif maupun nonaktif): setiap
    pemegang harus di dalam scope aktor (#72 menambah, #194 juga mengurangi; PO 26 Des 2026)."""
    actor = await _limiting_scope(session, actor_id)
    if actor is None:
        return
    tenant_id = await ensure_tenant_bound(session)
    holders = (
        await session.execute(
            sa.select(Membership.id, Membership.scope_all)
            .join(
                MembershipRole,
                sa.and_(
                    MembershipRole.tenant_id == Membership.tenant_id,
                    MembershipRole.membership_id == Membership.id,
                ),
            )
            .where(
                Membership.tenant_id == tenant_id,
                Membership.deleted_at.is_(None),
                MembershipRole.role_id == role_id,
                MembershipRole.deleted_at.is_(None),
            )
        )
    ).all()
    for membership_id, holder_all in holders:
        rows = await _member_scope_rows(session, membership_id)
        _check_within(actor, scope_all=holder_all, rows=rows)


async def _guard_role_holders_not_stronger(
    session: AsyncSession, actor_id: UUID, role_id: UUID
) -> None:
    """Aktor non-Owner tidak mengubah izin member yang izinnya lebih luas (#128), juga tidak lewat
    isi role yang dipegangnya (#258, PO 27 Des 2026): gabungan izin SEMUA role milik para pemegang
    role ini (aktif maupun nonaktif) ⊆ izin aktor. Kode usang diabaikan (tidak memberi hak)."""
    tenant_id = await ensure_tenant_bound(session)
    holders = (
        sa.select(MembershipRole.membership_id)
        .join(Membership, Membership.id == MembershipRole.membership_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.deleted_at.is_(None),
            MembershipRole.role_id == role_id,
            MembershipRole.deleted_at.is_(None),
        )
    )
    held_roles = sa.select(MembershipRole.role_id).where(
        MembershipRole.tenant_id == tenant_id,
        MembershipRole.membership_id.in_(holders),
        MembershipRole.deleted_at.is_(None),
    )
    roles = await session.scalars(
        sa.select(Role).where(
            Role.tenant_id == tenant_id, Role.id.in_(held_roles), Role.deleted_at.is_(None)
        )
    )
    codes: set[str] = set()
    for role in roles:
        if role.grants_all:  # pemegangnya Owner
            raise PermissionDenied()
        codes |= registered_permissions(role)
    await _guard_within_actor(session, actor_id, codes)


async def _member_scope_rows(session: AsyncSession, membership_id: UUID) -> list[ScopeRow]:
    rows = await MembershipScopeRepository(session).for_membership(membership_id)
    return [(r.company_id, r.branch_id, r.warehouse_id) for r in rows]


async def _ensure_roles_exist(session: AsyncSession, role_ids: Iterable[UUID]) -> None:
    """Role yang akan diberikan harus ada dan belum dihapus: FK tetap lolos untuk role terhapus.
    Dipanggil di bawah kunci tenant, jadi tidak berlomba dengan `delete_role`."""
    ids = set(role_ids)
    if not ids:
        return
    await ensure_tenant_bound(session)
    stmt = RoleRepository(session).select().with_only_columns(Role.id).where(Role.id.in_(ids))
    if ids != set((await session.scalars(stmt)).all()):
        raise RecordReferenceInvalid()


async def _role_permissions(session: AsyncSession, role_ids: Iterable[UUID]) -> set[str]:
    """Gabungan permission role yang belum dihapus, sama dengan yang benar-benar memberi hak: kode
    yang sudah dilepas dari registry tidak dihitung, jadi tidak menghalangi admin yang tak punya."""
    ids = set(role_ids)
    if not ids:
        return set()
    await ensure_tenant_bound(session)
    stmt = sa.select(Role.permissions).where(Role.id.in_(ids), Role.deleted_at.is_(None))
    rows = (await session.scalars(stmt)).all()
    return {code for codes in rows for code in codes if registry.is_registered(code)}


async def list_roles(session: AsyncSession, *, page: int, page_size: int) -> Page[Role]:
    return await RoleRepository(session).list_by_name(page=page, page_size=page_size)


async def get_role(session: AsyncSession, role_id: UUID) -> Role:
    role = await RoleRepository(session).get(role_id)
    if role is None:
        raise RecordNotFound()
    return role


async def add_role(session: AsyncSession, *, actor_id: UUID, **values: Any) -> Role:
    """`create_role` untuk API: `iam.role.create` dicek ulang di bawah kunci tenant, karena bisa
    dicabut selama request menunggu kunci itu."""
    await _serialize_authz_changes(session)
    await _guard_within_actor(session, actor_id, {ROLE_CREATE})
    return await create_role(session, actor_id=actor_id, **values)


async def edit_role(
    session: AsyncSession,
    *,
    actor_id: UUID,
    role_id: UUID,
    values: Mapping[str, Any],
    expected_version: int,
) -> Role:
    """Ubah role lewat API (#65): nama/deskripsi dan/atau permission dalam satu transaksi.

    Role adalah hak bersama semua pemegangnya, jadi aktor non-Owner:
    - hanya menyentuh role yang seluruh permission-nya ia pegang dan yang semua pemegangnya di dalam
      scope-nya. Juga untuk nama/deskripsi: nama yang ditukar dapat menipu orang yang menugaskannya;
    - tidak mengubah permission role yang ia pegang sendiri (izin sementara akan jadi permanen);
    - tidak mengubah permission role yang salah satu pemegangnya berizin lebih luas (#258);
    - tidak menyentuh role template bila scope-nya terbatas: template dipakai seluruh tenant.
    Role Owner hanya oleh Owner, dan daftar permission-nya tidak dapat diubah (403).
    """
    await _serialize_authz_changes(session)
    await _lock_target(session, Role, role_id)
    role = await get_role(session, role_id)
    is_owner, _ = await _actor_permissions(session, actor_id)
    if role.grants_all and (not is_owner or "permissions" in values):
        raise PermissionDenied()
    current = registered_permissions(role)
    await _guard_role_reach(session, actor_id, role, ROLE_EDIT)
    if role.version != expected_version:
        raise VersionConflict()
    labels = {k: values[k] for k in ("name", "description") if k in values}
    if any(getattr(role, key) != value for key, value in labels.items()):
        try:
            role = await update_role(session, actor_id=actor_id, role_id=role_id, values=labels)
        except IntegrityError as exc:
            raise _role_conflict(exc) from exc
    wanted = set(values["permissions"]) if "permissions" in values else set(role.permissions)
    changes_grants = "permissions" in values and wanted != current
    if changes_grants and not is_owner:
        if await _holds_role(session, actor_id, role_id):
            raise PermissionDenied()
        await _guard_role_holders_not_stronger(session, actor_id, role_id)
    if wanted != set(role.permissions):  # termasuk membuang kode usang yang tak tampak di API
        role = await set_role_permissions(
            session, actor_id=actor_id, role_id=role_id, permissions=values["permissions"]
        )
    return role


async def _guard_role_reach(session: AsyncSession, actor_id: UUID, role: Role, code: str) -> None:
    """Role yang boleh disentuh aktor non-Owner (lihat `edit_role`). Sebelum cek versi dan no-op,
    agar respons tidak bergantung pada isi role di luar jangkauan. `code` (izin aksinya) dicek
    ulang: bisa dicabut selama request menunggu kunci tenant."""
    await _guard_within_actor(session, actor_id, {code, *registered_permissions(role)})
    await _guard_role_holders_within_actor(session, actor_id, role.id)
    if role.template_key is not None and await _limiting_scope(session, actor_id) is not None:
        raise PermissionDenied()


async def delete_role(
    session: AsyncSession, *, actor_id: UUID, role_id: UUID, expected_version: int
) -> None:
    """Hapus role yang tidak dipakai (#271, keputusan PO 28 Des 2026): selama masih dipegang
    anggota (juga yang nonaktif) atau dirujuk modul lain → 409 berisi tempat pemakaiannya. Role
    Owner tidak pernah dapat dihapus. Batas aktor non-Owner sama dengan `edit_role`."""
    await _serialize_authz_changes(session)
    await _lock_target(session, Role, role_id, deleting=True)
    role = await get_role(session, role_id)
    if role.grants_all:
        raise PermissionDenied()
    await _guard_role_reach(session, actor_id, role, ROLE_DELETE)
    if role.version != expected_version:
        raise VersionConflict()
    held = ["member"] if await _has_holders(session, role_id) else []
    if used_by := held + await used_by_modules(session, role_id):
        raise RoleInUse(used_by)
    permissions = sorted(role.permissions)
    await RoleRepository(session).soft_delete(role_id, expected_version=expected_version)
    audit(
        session,
        "iam.role.deleted",
        actor_id,
        {"role_id": str(role_id), "name": role.name, "permissions": permissions},
    )


async def _has_holders(session: AsyncSession, role_id: UUID) -> bool:
    """Dipegang member mana pun yang belum dihapus, aktif maupun nonaktif."""
    tenant_id = await ensure_tenant_bound(session)
    stmt = (
        sa.select(MembershipRole.id)
        .join(Membership, Membership.id == MembershipRole.membership_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.deleted_at.is_(None),
            MembershipRole.role_id == role_id,
            MembershipRole.deleted_at.is_(None),
        )
        .limit(1)
    )
    return await session.scalar(stmt) is not None


def registered_permissions(role: Role) -> set[str]:
    """Permission role tanpa kode usang (menunya sudah tidak ada): tidak memberi hak apa pun."""
    return {code for code in role.permissions if registry.is_registered(code)}


async def _holds_role(session: AsyncSession, actor_id: UUID, role_id: UUID) -> bool:
    """Role ditugaskan ke aktor (status member diabaikan: menolak lebih aman)."""
    tenant_id = await ensure_tenant_bound(session)
    stmt = (
        sa.select(MembershipRole.id)
        .join(Membership, Membership.id == MembershipRole.membership_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == actor_id,
            Membership.deleted_at.is_(None),
            MembershipRole.role_id == role_id,
            MembershipRole.deleted_at.is_(None),
        )
    )
    return await session.scalar(stmt) is not None


def _role_conflict(exc: IntegrityError) -> Exception:
    unique = getattr(exc.orig, "sqlstate", None) == "23505"
    return RoleNameConflict() if unique else exc


async def create_role(
    session: AsyncSession,
    *,
    actor_id: UUID | None,
    name: str,
    description: str = "",
    permissions: Iterable[str] = (),
    template_key: str | None = None,
    grants_all: bool = False,
) -> Role:
    """Role kustom; `template_key` (juga yang dicadangkan, mis. owner) & `grants_all` ditolak."""
    if template_key is not None or grants_all:
        raise PermissionDenied()
    codes = sorted(set(permissions))
    unknown = [code for code in codes if not registry.is_registered(code)]
    if unknown:
        raise ValueError(f"unregistered permission codes: {unknown}")
    await _serialize_authz_changes(session)
    await _guard_within_actor(session, actor_id, {ROLE_CREATE, *codes})
    try:
        role = await RoleRepository(session).create(
            {"name": name, "description": description, "permissions": codes}
        )
    except IntegrityError as exc:
        raise _role_conflict(exc) from exc
    audit(
        session,
        "iam.role.created",
        actor_id,
        {"role_id": str(role.id), "name": name, "permissions": codes},
    )
    return role


async def update_role(
    session: AsyncSession, *, actor_id: UUID | None, role_id: UUID, values: Mapping[str, Any]
) -> Role:
    """Ubah nama/deskripsi role; `template_key` & `grants_all` tidak dapat diubah (403)."""
    repo = RoleRepository(session)
    await _serialize_authz_changes(session)  # semua penulis IAM: kunci ini pertama (#201)
    await _guard_within_actor(session, actor_id, {ROLE_EDIT})
    role = await repo.get(role_id)
    if role is None:
        raise RecordNotFound()
    if "template_key" in values and values["template_key"] != role.template_key:
        raise PermissionDenied()
    if "grants_all" in values and bool(values["grants_all"]) != role.grants_all:
        raise PermissionDenied()
    editable = {k: v for k, v in values.items() if k in ("name", "description")}
    updated = await repo.update(role_id, editable, expected_version=role.version)
    audit(
        session,
        "iam.role.updated",
        actor_id,
        {"role_id": str(role_id), "fields": sorted(editable)},
    )
    return updated


async def set_role_permissions(
    session: AsyncSession, *, actor_id: UUID | None, role_id: UUID, permissions: Iterable[str]
) -> Role:
    """Ganti permission role. Kode tak terdaftar → ValueError; kode lama yang usang ikut dibuang."""
    new = sorted(set(permissions))
    unknown = [code for code in new if not registry.is_registered(code)]
    if unknown:
        raise ValueError(f"unregistered permission codes: {unknown}")
    repo = RoleRepository(session)
    await _serialize_authz_changes(session)
    await _lock_target(session, Role, role_id)
    role = await repo.get(role_id)
    if role is None:
        raise RecordNotFound()
    if role.grants_all:
        raise ValueError("a grants_all role has no editable permission list")
    old = set(role.permissions)
    # Hanya mencabut / tanpa perubahan: tetap wajib `iam.role.edit`, bukan lolos tanpa cek (#260).
    await _guard_within_actor(session, actor_id, set(new) - old or {ROLE_EDIT})
    if set(new) != old:  # menambah maupun mencabut kode (#194)
        await _guard_role_holders_within_actor(session, actor_id, role_id)
    updated = await repo.update(role_id, {"permissions": new}, expected_version=role.version)
    added, removed = sorted(set(new) - old), sorted(old - set(new))
    audit(
        session,
        "iam.role.permissions_changed",
        actor_id,
        {"role_id": str(role_id), "added": added, "removed": removed},
    )
    return updated


async def replace_member_roles(
    session: AsyncSession,
    *,
    actor_id: UUID,
    membership_id: UUID,
    role_ids: Iterable[UUID],
    expected_version: int,
) -> None:
    """`assign_roles` untuk API (#65): lihat `_editable_member`."""
    await _editable_member(session, actor_id, membership_id, expected_version)
    await assign_roles(session, actor_id=actor_id, membership_id=membership_id, role_ids=role_ids)


async def replace_member_scopes(
    session: AsyncSession,
    *,
    actor_id: UUID,
    membership_id: UUID,
    scope_all: bool,
    scopes: Iterable[ScopeSpec],
    expected_version: int,
) -> None:
    """`set_scopes` untuk API (#65): lihat `_editable_member`; baris baru harus merujuk
    company/cabang/gudang yang masih ada (FK saja menerima yang di Recycle Bin)."""
    wanted = {spec.key(): spec for spec in scopes}
    await _editable_member(session, actor_id, membership_id, expected_version)
    added = wanted.keys() - set(await _member_scope_rows(session, membership_id))
    # Scope aktor dulu: di luar scope selalu 403, ada ataupun tidak ada.
    await _guard_scope_within_actor(session, actor_id, scope_all=scope_all, rows=added)
    if not await org_units_exist(session, added):
        raise RecordReferenceInvalid()
    await set_scopes(
        session,
        actor_id=actor_id,
        membership_id=membership_id,
        scopes=wanted.values(),
        scope_all=scope_all,
    )


async def _editable_member(
    session: AsyncSession, actor_id: UUID, membership_id: UUID, expected_version: int
) -> None:
    """Kunci tenant + target, lalu semua syarat mengubah akses member lewat API (#65).

    Di luar scope aktor = 404 (sama dengan tidak ada, konsisten dengan daftar member). Diri sendiri,
    Owner oleh non-Owner, dan member berizin lebih luas dari aktor = 403, dengan atau tanpa
    perubahan. Versi dicek terakhir. `iam.member.edit` dicek ulang: bisa dicabut selama request
    menunggu kunci tenant. `iam.member.view` ikut wajib karena respons memuat detail member.
    """
    await _serialize_authz_changes(session)
    await _lock_target(session, Membership, membership_id)
    membership = await MembershipRepository(session).get(membership_id)
    await _guard_within_actor(session, actor_id, {MEMBER_VIEW, MEMBER_EDIT})
    if membership is None or membership.status == INVITED:  # undangan: cabut lalu undang lagi
        raise RecordNotFound()
    _guard_not_self(membership, actor_id)
    try:
        await _guard_target_within_actor(session, actor_id, membership)
    except PermissionDenied:
        raise RecordNotFound() from None
    await _guard_owner_target(session, actor_id, membership_id)
    if membership.version != expected_version:
        raise VersionConflict()


async def assign_roles(
    session: AsyncSession, *, actor_id: UUID | None, membership_id: UUID, role_ids: Iterable[UUID]
) -> None:
    """Ganti seluruh role member dengan `role_ids` (diff ditambah/dilepas). Role yang ditambahkan
    oleh aktor non-Owner harus berisi permission yang dipegang aktor itu sendiri, dan perubahan apa
    pun butuh scope target ⊆ scope aktor (#72, #194)."""
    await _serialize_authz_changes(session)
    await _lock_target(session, Membership, membership_id)
    membership = await MembershipRepository(session).get(membership_id)
    if membership is None:
        raise RecordNotFound()
    repo = MembershipRoleRepository(session)
    wanted = set(role_ids)
    current = {mr.role_id: mr for mr in await repo.for_membership(membership_id)}
    changed = (wanted - current.keys()) | (current.keys() - wanted)
    # Sebelum cek perubahan: no-op pun ditolak di luar scope, agar tidak jadi oracle isi role
    # member di luar scope aktor (#194, temuan review security).
    await _guard_target_within_actor(session, actor_id, membership)
    if changed:
        _guard_not_self(membership, actor_id)
        await _ensure_roles_exist(session, wanted - current.keys())
        owner_changed = await _owner_role_ids(session, changed)
        if owner_changed:
            if actor_id is not None and not (await _actor_permissions(session, actor_id))[0]:
                raise PermissionDenied()  # hanya Owner yang memberi/mencabut role Owner
            if owner_changed & current.keys() and not owner_changed & wanted:
                await _guard_not_last_owner(session, membership_id)
        added_roles = wanted - current.keys()
        await _guard_within_actor(session, actor_id, await _role_permissions(session, added_roles))
    for role_id in sorted(wanted - current.keys()):
        await repo.create({"membership_id": membership_id, "role_id": role_id})
    for role_id in sorted(current.keys() - wanted):
        await repo.soft_delete(current[role_id].id, expected_version=current[role_id].version)
    added, removed = wanted - current.keys(), current.keys() - wanted
    if added or removed:
        await MembershipRepository(session).touch(membership)
        audit(
            session,
            "iam.member.roles_changed",
            actor_id,
            {
                "membership_id": str(membership_id),
                "added_role_ids": _ids(added),
                "removed_role_ids": _ids(removed),
            },
        )


async def set_scopes(
    session: AsyncSession,
    *,
    actor_id: UUID | None,
    membership_id: UUID,
    scopes: Iterable[ScopeSpec],
    scope_all: bool | None = None,
) -> None:
    """Ganti baris scope member (dan opsional `scope_all`); audit memuat sebelum/sesudah."""
    members = MembershipRepository(session)
    await _serialize_authz_changes(session)
    await _lock_target(session, Membership, membership_id)
    membership = await members.get(membership_id)
    if membership is None:
        raise RecordNotFound()
    await _guard_owner_target(session, actor_id, membership_id)
    # Scope target saat ini ⊆ aktor (#194), juga untuk no-op (tanpa oracle).
    await _guard_target_within_actor(session, actor_id, membership)
    repo = MembershipScopeRepository(session)
    wanted = {spec.key(): spec for spec in scopes}
    current = {
        (s.company_id, s.branch_id, s.warehouse_id): s
        for s in await repo.for_membership(membership_id)
    }
    if wanted.keys() != current.keys() or (
        scope_all is not None and scope_all != membership.scope_all
    ):
        _guard_not_self(membership, actor_id)
        # Yang ditambahkan juga ⊆ aktor (#72).
        granted_all = scope_all is True and not membership.scope_all
        added_rows = wanted.keys() - current.keys()
        await _guard_scope_within_actor(session, actor_id, scope_all=granted_all, rows=added_rows)
    for key in sorted(wanted.keys() - current.keys(), key=str):
        spec = wanted[key]
        await repo.create(
            {
                "membership_id": membership_id,
                "company_id": spec.company_id,
                "branch_id": spec.branch_id,
                "warehouse_id": spec.warehouse_id,
            }
        )
    for key in sorted(current.keys() - wanted.keys(), key=str):
        await repo.soft_delete(current[key].id, expected_version=current[key].version)
    before_all = membership.scope_all
    if scope_all is not None and scope_all != before_all:
        await members.update(
            membership_id, {"scope_all": scope_all}, expected_version=membership.version
        )
    elif wanted.keys() != current.keys():
        await members.touch(membership)
    after_all = before_all if scope_all is None else scope_all
    if wanted.keys() != current.keys() or after_all != before_all:
        audit(
            session,
            "iam.member.scopes_changed",
            actor_id,
            {
                "membership_id": str(membership_id),
                "before": {
                    "scope_all": before_all,
                    "scopes": sorted((ScopeSpec(*k).as_json() for k in current), key=str),
                },
                "after": {
                    "scope_all": after_all,
                    "scopes": sorted((ScopeSpec(*k).as_json() for k in wanted), key=str),
                },
            },
        )


async def set_member_status(
    session: AsyncSession, *, actor_id: UUID | None, membership_id: UUID, status: str
) -> Membership:
    """Aktifkan/nonaktifkan member. Aktor ≠ target; target Owner hanya oleh Owner; Owner aktif
    terakhir tidak boleh dinonaktifkan (409). `actor_id=None` = kode sistem."""
    if status not in MEMBERSHIP_STATUSES:
        raise ValueError(f"invalid membership status: {status!r}")
    repo = MembershipRepository(session)
    await _serialize_authz_changes(session)
    await _lock_target(session, Membership, membership_id)  # urutan lock: target → aktor
    membership = await repo.get(membership_id)
    # Bisa dicabut selama request menunggu kunci tenant (#260).
    await _guard_within_actor(session, actor_id, {MEMBER_EDIT})
    if membership is None or membership.status == INVITED:
        raise RecordNotFound()
    _guard_not_self(membership, actor_id)
    await _guard_owner_target(session, actor_id, membership_id)
    # Mengaktifkan ulang (#72) maupun menonaktifkan (#194): target di dalam scope aktor, dicek
    # sebelum no-op agar status member di luar scope tidak terbaca lewat 200 vs 403.
    await _guard_target_within_actor(session, actor_id, membership)
    before = membership.status
    if before == status:
        return membership
    if status != "active" and membership_id in await _active_owner_membership_ids(session):
        await _guard_not_last_owner(session, membership_id)
    if status == "active":
        await _ensure_seat(session)  # mengaktifkan ulang memakai kursi lagi
    updated = await repo.update(
        membership_id, {"status": status}, expected_version=membership.version
    )
    audit(
        session,
        "iam.member.status_changed",
        actor_id,
        {"membership_id": str(membership_id), "from": before, "to": status},
    )
    return updated
