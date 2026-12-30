"""Undangan anggota (#65, CORE-IAM-01; ADR 0008 §11, Keputusan PO 29 Des 2026).

Undangan = membership `invited` (tanpa user; role & scope sudah terpasang dan memakai kursi) + baris
`iam_invitations`. Dua cara menyampaikan, masing-masing dengan token sendiri: email (outbox) dan
tautan yang disalin admin. Token sekali pakai, berlaku 3 hari, hanya hash-nya yang disimpan.

- Yang boleh mengundang/mengelola: `iam.member.create`, dengan batas §9 yang sama seperti memberi
  role dan scope. Membuat tautan untuk undangan yang izinnya lebih luas = 403: pemegang tautan
  memperoleh izin itu.
- Akun dibuat baru hanya bila emailnya belum punya akun (`register`). Email yang sudah punya akun
  harus masuk dulu (`join`): pemegang tautan tidak pernah bisa mengganti kata sandi akun yang ada.
- Token hanya berlaku selama pembuatnya masih boleh memberi akses itu: disuspend, izinnya dikurangi,
  atau role undangannya diperluas melebihi izinnya = token mati sampai admin lain mengirim ulang.
- Token memuat id tenant (bukan rahasia) agar pencarian tetap di dalam RLS tenant itu.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.email_outbox import enqueue_email
from app.core.plain_name import plain_name
from app.core.plans.service import WRITABLE_STATUSES, EntitlementService
from app.core.security.tokens import hash_token, new_opaque_token
from app.core.tenancy.context import require_tenant_id, tenant_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import (
    AlreadyMember,
    InvitationAccountExists,
    InvitationEmailLimit,
    InvitationInvalid,
    InvitationOtherAccount,
    PermissionDenied,
    PlanReadOnly,
    RecordNotFound,
    RecordReferenceInvalid,
)
from app.framework.repository import Page, TenantRepository
from app.modules.auth.errors import TooManyAttempts
from app.modules.auth.models import User
from app.modules.auth.services import (
    AuthService,
    Principal,
    RequestMeta,
    create_user,
    hash_new_password,
    ip_rate_key,
    mailbox_of,
    mask_email,
    normalize_email,
)
from app.modules.iam.emails import INVITATION
from app.modules.iam.members import Viewer, roles_of, visible_to
from app.modules.iam.models import INVITED, Invitation, Membership, MembershipScope, Role
from app.modules.iam.services import (
    AUTHZ_LOCK_TIMEOUT,
    MEMBER_CREATE,
    MEMBER_VIEW,
    MembershipRepository,
    MembershipRoleRepository,
    MembershipScopeRepository,
    ScopeSpec,
    _guard_owner_target,
    _guard_scope_within_actor,
    _guard_target_within_actor,
    _guard_within_actor,
    _serialize_authz_changes,
    audit,
    create_membership,
    member_display_names,
    set_scopes,
)
from app.modules.org.services import org_units_exist

INVITATION_TTL = timedelta(days=3)
# (maks. permintaan, jendela detik); jendela ≤ `auth.services.FAILURE_MEMORY`.
MANAGE_PER_ACTOR = (60, 3600)
EMAIL_PER_RECIPIENT = (5, 86400)  # lintas tenant: alamat orang lain tidak boleh dibanjiri
EMAIL_PER_TENANT = (200, 86400)
# Trial bisa dibuat siapa saja (ADR 0022): semua undangan dihitung, juga yang tautannya disalin.
INVITES_PER_TRIAL = (20, 86400)
TOKEN_PER_IP = (60, 900)
_MAX_TOKEN_CHARS = 128
_TENANTS = sa.table("tenants", sa.column("id"), sa.column("name"), sa.column("status"))

Channel = Literal["email", "link"]


class InvitationRepository(TenantRepository[Invitation]):
    model = Invitation


@dataclass(frozen=True, slots=True)
class PendingInvitation:
    invitation: Invitation
    membership: Membership
    roles: list[Role]
    scopes: Sequence[MembershipScope]
    invited_by_name: str | None

    @property
    def expires_at(self) -> datetime | None:
        """Akhir masa berlaku token yang paling lama hidup; `None` = belum ada token."""
        ends = (self.invitation.email_expires_at, self.invitation.link_expires_at)
        return max((end for end in ends if end is not None), default=None)


@dataclass(frozen=True, slots=True)
class InvitationOffer:
    """Yang dilihat pemegang token sebelum menerima."""

    tenant_name: str
    invited_by_name: str
    email: str
    expires_at: datetime
    has_account: bool | None


@dataclass(frozen=True, slots=True)
class _Usable:
    invitation: Invitation
    channel: Channel
    expires_at: datetime
    tenant_name: str
    issued_by: UUID


def _now() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------------------------------ admin
async def list_pending(
    session: AsyncSession,
    viewer: Viewer,
    *,
    page: int,
    page_size: int,
    invitation_id: UUID | None = None,
) -> Page[PendingInvitation]:
    """Undangan yang belum diterima (juga yang kedaluwarsa) dalam jangkauan pemanggil, terbaru
    dulu. Jangkauannya sama dengan daftar member."""
    tenant_id = await ensure_tenant_bound(session)
    stmt = (
        sa.select(Invitation, Membership)
        .join(
            Membership,
            sa.and_(
                Membership.tenant_id == Invitation.tenant_id,
                Membership.id == Invitation.membership_id,
            ),
        )
        .where(
            Invitation.tenant_id == tenant_id,
            Invitation.deleted_at.is_(None),
            Invitation.accepted_at.is_(None),
            Membership.deleted_at.is_(None),
            visible_to(viewer),
        )
        .order_by(Invitation.created_at.desc(), Invitation.id)
        .offset((page - 1) * page_size)
        .limit(page_size + 1)
    )
    if invitation_id is not None:
        stmt = stmt.where(Invitation.id == invitation_id)
    found = (await session.execute(stmt)).all()
    rows = found[:page_size]
    ids = [membership.id for _, membership in rows]
    roles = await roles_of(session, ids, contents=False)
    scopes: dict[UUID, list[MembershipScope]] = {}
    scope_stmt = MembershipScopeRepository(session).select()
    for row in await session.scalars(scope_stmt.where(MembershipScope.membership_id.in_(ids))):
        scopes.setdefault(row.membership_id, []).append(row)
    names = await member_display_names(session, [i.created_by for i, _ in rows if i.created_by])
    items = [
        PendingInvitation(
            i,
            m,
            roles.get(m.id, []),
            scopes.get(m.id, []),
            names.get(i.created_by) or None if i.created_by else None,
        )
        for i, m in rows
    ]
    return Page(items, page, page_size, has_more=len(found) > page_size)


async def invite(
    session: AsyncSession,
    *,
    auth: AuthService,
    actor_id: UUID,
    email: str,
    role_ids: Iterable[UUID],
    scope_all: bool,
    scopes: Iterable[ScopeSpec],
    email_lang: str | None,
) -> Invitation:
    """Buat undangan dan kirim emailnya dalam bahasa `email_lang`; `None` = tanpa email (admin
    menyalin tautan). `auth` = pencatat batas laju."""
    email = normalize_email(email)
    wanted = {spec.key(): spec for spec in scopes}
    await _serialize_authz_changes(session)
    # Izin dicek ulang di bawah kunci; `view` ikut wajib karena respons memuat undangannya.
    await _guard_within_actor(session, actor_id, {MEMBER_VIEW, MEMBER_CREATE})
    await _guard_scope_within_actor(session, actor_id, scope_all=scope_all, rows=wanted)
    if not await org_units_exist(session, wanted):
        raise RecordReferenceInvalid()
    if await _is_listed(session, email):
        raise AlreadyMember()
    await _limit_sending(session, auth, email, by_email=email_lang is not None)
    membership = await create_membership(
        session, user_id=None, scope_all=scope_all, role_ids=role_ids, actor_id=actor_id
    )
    if wanted:
        await set_scopes(
            session, actor_id=actor_id, membership_id=membership.id, scopes=wanted.values()
        )
    invitation = await InvitationRepository(session).create(
        {"membership_id": membership.id, "email": email}
    )
    _audit(session, "created", actor_id, invitation)
    if email_lang is not None:
        await _send(session, invitation, actor_id, email_lang)
    return invitation


async def resend(
    session: AsyncSession,
    *,
    auth: AuthService,
    actor_id: UUID,
    invitation_id: UUID,
    email_lang: str,
) -> Invitation:
    """Kirim ulang email dengan token baru; tautan di email sebelumnya langsung mati."""
    invitation, _ = await _manageable(session, actor_id, invitation_id)
    await _limit_sending(session, auth, invitation.email, by_email=True)
    await _send(session, invitation, actor_id, email_lang)
    _audit(session, "resent", actor_id, invitation)
    return invitation


async def new_link(
    session: AsyncSession, *, actor_id: UUID, invitation_id: UUID
) -> tuple[str, datetime]:
    """Token tautan baru untuk disalin admin (hanya bisa dilihat sekali); yang lama mati."""
    invitation, _ = await _manageable(session, actor_id, invitation_id)
    issued = await _issue(session, invitation, "link", actor_id)
    _audit(session, "link_created", actor_id, invitation)
    return issued


async def revoke(session: AsyncSession, *, actor_id: UUID, invitation_id: UUID) -> None:
    """Cabut undangan: semua tokennya mati dan kursinya kembali."""
    invitation, membership = await _manageable(session, actor_id, invitation_id)
    invitation = await _without_tokens(session, invitation)
    for children in (MembershipRoleRepository(session), MembershipScopeRepository(session)):
        for row in await children.for_membership(membership.id):
            await children.soft_delete(row.id, expected_version=row.version)
    await InvitationRepository(session).soft_delete(
        invitation.id, expected_version=invitation.version
    )
    await MembershipRepository(session).soft_delete(
        membership.id, expected_version=membership.version
    )
    _audit(session, "revoked", actor_id, invitation)


async def _manageable(
    session: AsyncSession, actor_id: UUID, invitation_id: UUID
) -> tuple[Invitation, Membership]:
    """Kunci tenant, lalu batas §9 terhadap membership yang diundang (lihat `_editable_member`):
    di luar scope aktor = 404, berizin lebih luas dari aktor = 403."""
    await _serialize_authz_changes(session)
    await _guard_within_actor(session, actor_id, {MEMBER_VIEW, MEMBER_CREATE})
    stmt = (
        InvitationRepository(session)
        .select()
        .where(Invitation.id == invitation_id, Invitation.accepted_at.is_(None))
        .execution_options(populate_existing=True)
    )
    invitation = (await session.scalars(stmt)).one_or_none()
    if invitation is None:
        raise RecordNotFound()
    membership = await MembershipRepository(session).get(invitation.membership_id)
    if membership is None:
        raise RecordNotFound()
    try:
        await _guard_target_within_actor(session, actor_id, membership)
    except PermissionDenied:
        raise RecordNotFound() from None
    await _guard_owner_target(session, actor_id, membership.id)
    return invitation, membership


async def _limit_sending(
    session: AsyncSession, auth: AuthService, email: str, *, by_email: bool
) -> None:
    """Setelah guard dan sebelum menulis apa pun (lihat `enforce_rate`)."""
    tenant = str(require_tenant_id())
    trial = (await EntitlementService(session).current()).status == "trial"
    total = (auth.settings.trial_invite_emails_per_day, 86_400)
    if trial and by_email:
        # Diperiksa lebih dulu, supaya penolakan karena tenant lain tidak memakan jatah tenant ini.
        try:
            await auth.check_rate("invite-trial-total", "all", total)
        except TooManyAttempts:
            raise InvitationEmailLimit() from None
    if trial:
        await auth.enforce_rate("invite-trial", tenant, INVITES_PER_TRIAL, commit=False)
    if by_email:
        await auth.enforce_rate("invite-tenant", tenant, EMAIL_PER_TENANT, commit=False)
        await auth.enforce_rate(
            "invite-email", mailbox_of(email), EMAIL_PER_RECIPIENT, commit=False
        )
    if trial and by_email:  # terakhir: barisnya dipakai semua tenant Trial, jadi dikunci sebentar
        try:
            await auth.enforce_rate("invite-trial-total", "all", total, commit=False)
        except TooManyAttempts:  # jatah terakhir diambil tenant lain sejak diperiksa di atas
            raise InvitationEmailLimit() from None


async def _is_listed(session: AsyncSession, email: str) -> bool:
    """Sudah menjadi member (aktif maupun nonaktif) atau sudah punya undangan yang menunggu."""
    tenant_id = await ensure_tenant_bound(session)
    member = (
        sa.select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.deleted_at.is_(None),
            User.email == email,
        )
    )
    pending = sa.select(Invitation.id).where(
        Invitation.tenant_id == tenant_id,
        Invitation.deleted_at.is_(None),
        Invitation.accepted_at.is_(None),
        Invitation.email == email,
    )
    return bool(await session.scalar(sa.select(sa.or_(member.exists(), pending.exists()))))


async def _issue(
    session: AsyncSession, invitation: Invitation, channel: Channel, actor_id: UUID
) -> tuple[str, datetime]:
    token = f"{require_tenant_id().hex}.{new_opaque_token()}"
    expires_at = _now() + INVITATION_TTL
    await InvitationRepository(session).update(
        invitation.id,
        {
            f"{channel}_token_hash": hash_token(token),
            f"{channel}_expires_at": expires_at,
            f"{channel}_issued_by": actor_id,
        },
        expected_version=invitation.version,
    )
    return token, expires_at


async def _user_name(session: AsyncSession, user_id: UUID) -> str | None:
    name: str | None = await session.scalar(sa.select(User.full_name).where(User.id == user_id))
    return name


async def _send(session: AsyncSession, invitation: Invitation, actor_id: UUID, lang: str) -> None:
    token, expires_at = await _issue(session, invitation, "email", actor_id)
    tenant = await session.scalar(
        sa.select(_TENANTS.c.name).where(_TENANTS.c.id == require_tenant_id())
    )
    enqueue_email(
        session,
        template=INVITATION,
        recipient=invitation.email,
        params={
            "token": token,
            "lang": lang,
            "tenant": tenant,
            "inviter": await _user_name(session, actor_id),
            "days": INVITATION_TTL.days,
        },
        expires_at=expires_at,
    )


async def _without_tokens(session: AsyncSession, invitation: Invitation) -> Invitation:
    return await InvitationRepository(session).update(
        invitation.id,
        {"email_token_hash": None, "link_token_hash": None},
        expected_version=invitation.version,
    )


def _audit(
    session: AsyncSession, action: str, actor_id: UUID, invitation: Invitation, **extra: str
) -> None:
    audit(
        session,
        f"iam.invitation.{action}",
        actor_id,
        {
            "invitation_id": str(invitation.id),
            "membership_id": str(invitation.membership_id),
            "email": mask_email(invitation.email),
            **extra,
        },
    )


# --------------------------------------------------------------------------------- penerima
def _tenant_of(token: str) -> UUID:
    head, _, secret = token.partition(".")
    if len(token) > _MAX_TOKEN_CHARS or not secret or not token.isascii():
        raise InvitationInvalid()
    try:
        return UUID(hex=head)
    except ValueError:
        raise InvitationInvalid() from None


async def _usable(session: AsyncSession, token: str) -> _Usable:
    """Undangan untuk `token` di tenant konteks; alasan apa pun tidak bisa dipakai = galat sama."""
    digest = hash_token(token)
    stmt = (
        InvitationRepository(session)
        .select()
        .where(
            Invitation.accepted_at.is_(None),
            sa.or_(Invitation.email_token_hash == digest, Invitation.link_token_hash == digest),
        )
        .execution_options(populate_existing=True)
    )
    tenant_id = await ensure_tenant_bound(session)
    invitation = (await session.scalars(stmt)).one_or_none()
    if invitation is None:
        raise InvitationInvalid()
    by_email = invitation.email_token_hash == digest
    expires_at = invitation.email_expires_at if by_email else invitation.link_expires_at
    tenant_name = await session.scalar(
        sa.select(_TENANTS.c.name).where(_TENANTS.c.id == tenant_id, _TENANTS.c.status == "active")
    )
    issuer = invitation.email_issued_by if by_email else invitation.link_issued_by
    if expires_at is None or expires_at <= _now() or tenant_name is None or issuer is None:
        raise InvitationInvalid()
    await _check_issuer(session, issuer, invitation)
    return _Usable(invitation, "email" if by_email else "link", expires_at, tenant_name, issuer)


async def _peek(session: AsyncSession, token: str) -> _Usable:
    """Cek awal tanpa kunci tenant. Guard-nya mengunci baris pembuat token (`FOR SHARE`), jadi
    tunggunya dibatasi dan pemanggil harus segera commit; keputusan akhirnya di `_claim`."""
    await session.execute(sa.select(sa.func.set_config("lock_timeout", AUTHZ_LOCK_TIMEOUT, True)))
    return await _usable(session, token)


async def _check_issuer(session: AsyncSession, issuer: UUID, invitation: Invitation) -> None:
    """Guard `_manageable` diulang terhadap pembuat token saat token dipakai: tanpa ini orang yang
    disuspend bisa kembali lewat tautan yang ia salin sebelumnya."""
    membership = await MembershipRepository(session).get(invitation.membership_id)
    if membership is None:
        raise InvitationInvalid()
    try:
        await _guard_within_actor(session, issuer, {MEMBER_VIEW, MEMBER_CREATE})
        await _guard_target_within_actor(session, issuer, membership)
        await _guard_owner_target(session, issuer, membership.id)
    except PermissionDenied:
        raise InvitationInvalid() from None


async def _has_account(session: AsyncSession, email: str) -> bool:
    return await session.scalar(sa.select(User.id).where(User.email == email)) is not None


async def look_up(auth: AuthService, token: str, meta: RequestMeta) -> InvitationOffer:
    """Isi undangan untuk halaman penerimaan. Tidak memakai tokennya."""
    await auth.enforce_rate("invite-ip", ip_rate_key(meta.ip_address), TOKEN_PER_IP)
    with tenant_context(_tenant_of(token)):
        usable = await _peek(auth.session, token)
        email = usable.invitation.email
        # Pembuat token ini, bukan pembuat undangan: tautan bisa disalin ulang oleh admin lain.
        inviter = await _user_name(auth.session, usable.issued_by)
        offer = InvitationOffer(
            tenant_name=plain_name(usable.tenant_name),
            invited_by_name=plain_name(inviter or ""),
            email=email,
            expires_at=usable.expires_at,
            # Tautan salinan bisa dibuka pembuatnya sendiri: tanpa ini admin tenant mana pun bisa
            # memeriksa email orang lain (#384). Token dari email hanya sampai ke pemiliknya.
            has_account=(
                await _has_account(auth.session, email) if usable.channel == "email" else None
            ),
        )
        await auth.session.commit()  # lepas kunci baris dari `_check_issuer`
        return offer


async def register(
    auth: AuthService, token: str, *, full_name: str, password: str, meta: RequestMeta, lang: str
) -> UUID:
    """Terima undangan dengan membuat akun baru untuk email yang diundang; kembalikan id tenant.
    Penerima lalu masuk seperti biasa. Email yang sudah punya akun ditolak (409)."""
    session = auth.session
    await auth.enforce_rate("invite-ip", ip_rate_key(meta.ip_address), TOKEN_PER_IP)
    tenant_id = _tenant_of(token)
    with tenant_context(tenant_id):
        await _peek(session, token)
        await session.commit()  # tidak menahan koneksi selama Argon2; dicek ulang di bawah kunci
    password_hash = await hash_new_password(password)
    with tenant_context(tenant_id):
        usable = await _claim(session, token)
        try:
            async with session.begin_nested():
                user = await create_user(
                    session,
                    email=usable.invitation.email,
                    full_name=full_name,
                    password_hash=password_hash,
                    locale=lang,
                    email_verified=usable.channel == "email",
                )
        except IntegrityError:
            # Sengaja baru ketahuan di sini: memeriksa akun lebih awal membuat setiap kegagalan
            # sesudahnya (kata sandi, undangan dicabut, Trial habis) menjadi cara menebak email
            # yang punya akun tanpa membuat akun (#384).
            raise InvitationAccountExists() from None
    await _activate(session, tenant_id, usable, user.id)
    await session.commit()
    return tenant_id


async def join(auth: AuthService, token: str, *, principal: Principal, meta: RequestMeta) -> UUID:
    """Terima undangan dengan akun yang sedang masuk; emailnya harus yang diundang."""
    session = auth.session
    await auth.enforce_rate("invite-ip", ip_rate_key(meta.ip_address), TOKEN_PER_IP)
    tenant_id = _tenant_of(token)
    with tenant_context(tenant_id):
        await _peek(session, token)  # token salah tidak sampai menunggu kunci tenant
        await session.commit()
        usable = await _claim(session, token)
        email = await session.scalar(
            sa.select(User.email).where(User.id == principal.user_id, User.is_active)
        )
        if email != usable.invitation.email:
            raise InvitationOtherAccount()
    await _activate(session, tenant_id, usable, principal.user_id)
    await session.commit()
    return tenant_id


async def _claim(session: AsyncSession, token: str) -> _Usable:
    """Undangan yang siap diterima, di bawah kunci tenant: dua penerimaan (atau pencabutan)
    bersamaan berjalan bergantian, dan yang kedua melihat token yang sudah kosong."""
    await _serialize_authz_changes(session)
    usable = await _usable(session, token)
    if (await EntitlementService(session).current()).status not in WRITABLE_STATUSES:
        raise PlanReadOnly()  # keanggotaan baru = tulis (ADR 0020 §6)
    return usable


async def _activate(session: AsyncSession, tenant_id: UUID, usable: _Usable, user_id: UUID) -> None:
    """Sambungkan membership `invited` ke user dan habiskan kedua token. Akun lama yang bergabung
    tidak menjadi terbukti emailnya: pembuat akunnya bisa masih tahu kata sandinya (ADR 0006 §6)."""
    with tenant_context(tenant_id, user_id=user_id):
        members = MembershipRepository(session)
        membership = await members.get(usable.invitation.membership_id)
        if membership is None or membership.status != INVITED:
            raise InvitationInvalid()
        try:
            await members.update(
                membership.id,
                {"user_id": user_id, "status": "active"},
                expected_version=membership.version,
            )
        except IntegrityError:  # sudah menjadi member lewat jalur lain
            raise AlreadyMember() from None
        invitation = await _without_tokens(session, usable.invitation)
        invitation = await InvitationRepository(session).update(
            invitation.id,
            {"accepted_at": _now(), "accepted_via": usable.channel},
            expected_version=invitation.version,
        )
        _audit(session, "accepted", user_id, invitation, via=usable.channel)
