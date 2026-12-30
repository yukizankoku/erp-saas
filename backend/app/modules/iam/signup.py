"""Pendaftaran mandiri (#26, CORE-ORG-01; ADR 0022): email → tautan → akun, tenant, dan Trial.

Akun dan tenant baru ada setelah pemegang tautan membuktikan emailnya, dalam satu transaksi. Email
yang sudah punya akun tidak bisa mendaftar, jadi satu email hanya mendapat satu tenant (dan satu
Trial) lewat jalur ini. Tertutup kecuali `SIGNUP_ENABLED`.
"""

import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.email_outbox import enqueue_email
from app.core.ids import uuid7
from app.core.security.tokens import hash_token, new_opaque_token
from app.framework.errors import SignupAccountExists, SignupClosed, SignupInvalid
from app.modules.auth.errors import TooManyAttempts
from app.modules.auth.models import SecurityEvent, Signup, User
from app.modules.auth.services import (
    AuthService,
    RequestMeta,
    create_user,
    drop_photo,
    hash_new_password,
    ip_rate_key,
    mailbox_of,
    mask_email,
    normalize_email,
    restart_account,
)
from app.modules.iam.emails import SIGNUP_EXISTING, SIGNUP_LINK
from app.modules.iam.provisioning import provision_tenant

LINK_HOURS = 24
# (maks. permintaan, panjang jendela detik), lihat `AuthService.enforce_rate`.
REQUEST_PER_IP = (10, 3600)
REQUEST_PER_EMAIL = (3, 3600)
REQUEST_PER_EMAIL_DAILY = (5, 86_400)
TOKEN_PER_IP = (20, 900)
CREATE_PER_IP = (5, 86_400)
_MAX_TOKEN_CHARS = 128


@dataclass(frozen=True, slots=True)
class SignupOffer:
    """Yang dilihat pemegang tautan. `existing_account`: melanjutkan mengganti kata sandi akun yang
    sudah ada (lihat `_claimable`)."""

    email: str
    expires_at: datetime
    existing_account: bool


def _now() -> datetime:
    return datetime.now(UTC)


def ensure_open(auth: AuthService) -> None:
    if not auth.settings.signup_enabled:
        raise SignupClosed()


def tenant_slug(name: str) -> str:
    """Slug dari nama perusahaan. Selalu berakhiran acak: slug yang polos atau berakhiran tergantung
    sudah dipakai atau belum akan membocorkan siapa saja pelanggan kita."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", ascii_name)[:40].strip("-")
    return f"{base or 'tenant'}-{secrets.token_hex(4)}"


async def request(auth: AuthService, email: str, meta: RequestMeta, lang: str) -> None:
    """Kirim tautan pendaftaran, atau ajakan masuk bila email sudah punya akun. Pemanggil selalu
    menjawab 202 yang sama, jadi halaman ini tidak bisa dipakai menebak email yang terdaftar."""
    ensure_open(auth)
    session = auth.session
    email = normalize_email(email)
    await auth.enforce_rate("signup-ip", ip_rate_key(meta.ip_address), REQUEST_PER_IP)
    # Diperiksa sebelum batas per email, supaya 429 di sini tidak bergantung pada alamatnya.
    total = (auth.settings.signup_emails_per_day, 86_400)
    await auth.check_rate("signup-total", "all", total)
    # Alias `+` dihitung bersama, tetapi terpisah dari alamat polosnya: orang lain yang menghabiskan
    # jatah alias tidak menghalangi pemilik alamat itu mendaftar.
    mailbox = mailbox_of(email)
    kind = "email" if mailbox == email else "alias"
    try:
        await auth.enforce_rate(f"signup-{kind}", mailbox, REQUEST_PER_EMAIL)
        await auth.enforce_rate(f"signup-{kind}-day", mailbox, REQUEST_PER_EMAIL_DAILY)
    except TooManyAttempts:
        return  # diam-diam: 429 di sini memberi tahu bahwa alamat ini sudah dicoba orang lain
    # Dihitung hanya untuk email yang benar-benar dikirim: permintaan yang dibuang di atas tidak
    # ikut menghabiskan jatah semua orang.
    await auth.enforce_rate("signup-total", "all", total)
    now = _now()
    expires_at = now + timedelta(hours=LINK_HOURS)
    params: dict[str, object] = {"lang": lang}
    template = SIGNUP_EXISTING
    if _claimable(await _account(session, email)):
        template = SIGNUP_LINK
        token = new_opaque_token()
        params |= {"token": token, "hours": LINK_HOURS}
        fresh = {"token_hash": hash_token(token), "created_at": now, "expires_at": expires_at}
        # Satu tautan aktif per email: permintaan baru mematikan tautan lama.
        await session.execute(
            pg_insert(Signup)
            .values(id=uuid7(), email=email, **fresh)
            .on_conflict_do_update(
                index_elements=[Signup.email], index_where=Signup.used_at.is_(None), set_=fresh
            )
        )
    enqueue_email(session, template=template, recipient=email, params=params, expires_at=expires_at)
    _log(session, "signup.requested", meta, email=mask_email(email))
    await session.commit()


async def look_up(auth: AuthService, token: str, meta: RequestMeta) -> SignupOffer:
    """Pendaftaran untuk halaman pengisian data. Tidak memakai tokennya."""
    ensure_open(auth)
    await auth.enforce_rate("signup-token-ip", ip_rate_key(meta.ip_address), TOKEN_PER_IP)
    signup, account = await _usable(auth.session, token)
    return SignupOffer(signup.email, signup.expires_at, existing_account=account is not None)


async def complete(
    auth: AuthService,
    token: str,
    *,
    full_name: str,
    password: str,
    company_name: str,
    industry: str | None,
    meta: RequestMeta,
    lang: str,
) -> UUID:
    """Buat akun, tenant dengan role bawaan, dan Trial; pendaftar menjadi Owner. Kembalikan id
    tenant. Tanpa sesi: pendaftar lalu masuk seperti biasa.

    Akun yang emailnya belum terbukti diambil alih, sama seperti lewat reset kata sandi (#384,
    keputusan PO). Keanggotaannya di tenant lain tetap: bisa jadi itu memang tempat ia bekerja."""
    session = auth.session
    await look_up(auth, token, meta)
    await session.commit()  # tidak menahan koneksi selama Argon2; dicek ulang di bawah kunci
    password_hash = await hash_new_password(password)
    await auth.enforce_rate(
        "signup-create-ip", ip_rate_key(meta.ip_address), CREATE_PER_IP, commit=False
    )
    signup, user = await _usable(session, token, lock=True)
    if user is not None:
        now = _now()
        if await restart_account(session, user, password_hash, now, lang=lang):
            _log(session, "mfa.disabled", meta, user_id=user.id, reason="email_first_verified")
        await drop_photo(session, user)  # nama dan foto lama milik orang yang membuat akunnya
        user.full_name = full_name
        user.locale = lang
        _log(session, "signup.account_claimed", meta, user_id=user.id)
        await session.flush()
    else:
        try:
            async with session.begin_nested():
                user = await create_user(
                    session,
                    email=signup.email,
                    full_name=full_name,
                    password_hash=password_hash,
                    locale=lang,
                    email_verified=True,
                )
        except IntegrityError:  # akun dibuat bersamaan, mis. lewat undangan
            raise SignupAccountExists() from None
    tenant = await provision_tenant(
        session, name=company_name, slug=tenant_slug(company_name), owner_user_id=user.id
    )
    signup.used_at = _now()
    signup.email = mask_email(signup.email)  # alamat utuhnya sudah ada di akunnya
    signup.industry = industry
    signup.created_tenant_id = tenant.id
    _log(session, "signup.completed", meta, user_id=user.id, tenant_id=str(tenant.id))
    await session.commit()
    return tenant.id


async def _usable(
    session: AsyncSession, token: str, *, lock: bool = False
) -> tuple[Signup, User | None]:
    """Pendaftaran untuk `token`, dan akun yang akan diambil alih bila ada; salah, terpakai,
    diganti, dan kedaluwarsa = galat yang sama. `lock` mengunci keduanya."""
    if len(token) > _MAX_TOKEN_CHARS or not token.isascii():
        raise SignupInvalid()
    stmt = (
        sa.select(Signup)
        .where(
            Signup.token_hash == hash_token(token),
            Signup.used_at.is_(None),
            Signup.expires_at > _now(),
        )
        .execution_options(populate_existing=True)
    )
    signup = await session.scalar(stmt.with_for_update() if lock else stmt)
    if signup is None:
        raise SignupInvalid()
    account = await _account(session, signup.email, lock=lock)
    if not _claimable(account):  # mis. menerima undangan lewat email sesudah meminta tautan
        raise SignupAccountExists()
    return signup, account


async def _account(session: AsyncSession, email: str, *, lock: bool = False) -> User | None:
    stmt = sa.select(User).where(User.email == email).execution_options(populate_existing=True)
    user: User | None = await session.scalar(stmt.with_for_update() if lock else stmt)
    return user


def _claimable(account: User | None) -> bool:
    """Alamat ini bisa didaftarkan: belum punya akun, atau akunnya dibuat lewat tautan undangan yang
    disalin sehingga belum ada yang membuktikan memegang emailnya (#289)."""
    return account is None or (account.is_active and account.email_verified_at is None)


def _log(
    session: AsyncSession,
    event_type: str,
    meta: RequestMeta,
    user_id: UUID | None = None,
    **details: str,
) -> None:
    session.add(
        SecurityEvent(
            event_type=event_type,
            user_id=user_id,
            ip_address=meta.ip_address,
            user_agent=meta.user_agent[:500],
            details=details,
        )
    )
