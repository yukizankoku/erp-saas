"""Pemilihan adapter dari settings (env). Dependency FastAPI: `Depends(get_storage)` dst."""

import logging
from collections.abc import Callable
from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.adapters.jobs import MemoryJobQueue
from app.core.adapters.mailer import ConsoleMailer, MemoryMailer, ResendMailer
from app.core.adapters.pdf import UnavailablePdfRenderer
from app.core.adapters.pg_jobs import PostgresJobQueue, PostgresJobRunner
from app.core.adapters.realtime import MemoryRealtime
from app.core.adapters.storage import LocalFileStorage, MemoryStorage, UrlSigner
from app.core.config import Settings, get_settings
from app.core.db import get_engine
from app.core.ports.jobs import JobQueue, JobRunner
from app.core.ports.mailer import Mailer
from app.core.ports.pdf import PdfRenderer
from app.core.ports.realtime import Realtime
from app.core.ports.storage import ObjectStorage
from app.core.security.field_crypto import (
    DEV_KEY,
    DEV_KEY_ID,
    FieldCipher,
    FieldCryptoUnavailable,
    parse_keys,
)
from app.core.security.tokens import AccessTokenCodec

logger = logging.getLogger(__name__)


class UnknownBackendError(RuntimeError):
    pass


def _choose[T](setting: str, value: str, options: dict[str, Callable[[], T]]) -> T:
    try:
        factory = options[value]
    except KeyError:
        allowed = ", ".join(sorted(options))
        raise UnknownBackendError(
            f"{setting}={value!r} is not supported (allowed: {allowed})"
        ) from None
    return factory()


def build_storage(s: Settings) -> ObjectStorage:
    signer = UrlSigner(s.storage_signing_secret)
    options: dict[str, Callable[[], ObjectStorage]] = {
        "local": lambda: LocalFileStorage(s.storage_local_root, signer),
        "memory": lambda: MemoryStorage(signer),
    }
    return _choose("STORAGE_BACKEND", s.storage_backend, options)


def build_mailer(s: Settings) -> Mailer:
    def resend() -> Mailer:
        key = s.resend_api_key.get_secret_value() if s.resend_api_key else ""
        return ResendMailer(key, s.mail_from or "")

    options: dict[str, Callable[[], Mailer]] = {
        "console": ConsoleMailer,
        "memory": MemoryMailer,
        "resend": resend,
    }
    return _choose("MAILER_BACKEND", s.mailer_backend, options)


def build_job_queue(s: Settings) -> JobQueue:
    # Postgres: engine dibuat saat pertama dipakai (bukan saat build) dan memakai role aplikasi.
    options: dict[str, Callable[[], JobQueue]] = {
        "memory": MemoryJobQueue,
        "postgres": lambda: PostgresJobQueue(_pg_sessions()),
    }
    return _choose("JOBQUEUE_BACKEND", s.jobqueue_backend, options)


def _pg_sessions() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


def build_job_runner(s: Settings) -> JobRunner:
    if s.jobqueue_backend == "postgres":
        return PostgresJobRunner(_pg_sessions(), lease_seconds=s.job_lease_seconds)
    backend = _job_backend()  # memory (atau nilai tak dikenal -> UnknownBackendError)
    assert isinstance(backend, JobRunner)
    return backend


def build_realtime(s: Settings) -> Realtime:
    return _choose("REALTIME_BACKEND", s.realtime_backend, {"memory": MemoryRealtime})


class UnsafeBackendError(RuntimeError):
    """Backend dev/test dipakai di staging/production."""


_GUARDED_ENVS = ("staging", "production")


def unsafe_reasons(s: Settings) -> dict[str, str]:
    """Komponen -> alasan tak aman di staging/production. Tanpa nilai secret. Tidak melempar."""
    if s.environment not in _GUARDED_ENVS:
        return {}
    dev = {
        "storage": (s.storage_backend, {"local", "memory"}),
        "jobqueue": (s.jobqueue_backend, {"memory"}),  # "postgres" aman
        "realtime": (s.realtime_backend, {"memory"}),
    }
    out = {
        name: f"{name} backend {value!r} is for dev/test only"
        for name, (value, banned) in dev.items()
        if value in banned
    }
    if s.mailer_backend != "resend":
        out["mailer"] = f"mailer backend {s.mailer_backend!r} is not allowed; use 'resend'"
    elif not (s.resend_api_key and s.resend_api_key.get_secret_value()) or not s.mail_from:
        out["mailer"] = "RESEND_API_KEY or MAIL_FROM is not set"
    if len(s.storage_signing_secret or "") < 32:
        reason = "STORAGE_SIGNING_SECRET is missing or shorter than 32 characters"
        out["storage"] = f"{out['storage']}; {reason}" if "storage" in out else reason
    auth = []
    if len(s.auth_token_secret or "") < 32:
        auth.append("AUTH_TOKEN_SECRET is missing or shorter than 32 characters")
    if not s.client_ip_header:
        # Di belakang proxy (Vercel/nginx) semua klien berbagi satu bucket rate limit IP.
        auth.append("CLIENT_IP_HEADER is not set")
    secret = s.outbox_dispatch_secret.get_secret_value() if s.outbox_dispatch_secret else ""
    if len(secret) < 32:
        out["outbox"] = "OUTBOX_DISPATCH_SECRET is missing or shorter than 32 characters"
    if auth:
        out["auth"] = "; ".join(auth)
    try:
        parse_keys(s.field_encryption_keys.get_secret_value() if s.field_encryption_keys else "")
    except FieldCryptoUnavailable as exc:
        out["field_crypto"] = str(exc)
    return out


def warn_unsafe_backends(s: Settings) -> None:
    """Dipanggil `create_app()`: hanya log peringatan (aplikasi tetap boot)."""
    for name, reason in unsafe_reasons(s).items():
        logger.warning("unsafe %s in %s: %s", name, s.environment, reason)


def _guard(s: Settings, component: str) -> None:
    reason = unsafe_reasons(s).get(component)
    if reason:
        raise UnsafeBackendError(f"{reason} (environment={s.environment})")


# Singleton per proses (adapter in-memory harus berbagi state antar request).
@lru_cache
def get_storage() -> ObjectStorage:
    settings = get_settings()
    _guard(settings, "storage")
    return build_storage(settings)


def get_storage_provider() -> Callable[[], ObjectStorage]:
    """Dependency untuk endpoint yang hanya kadang butuh storage (guard tak dijalankan dini)."""
    return get_storage


@lru_cache
def get_mailer() -> Mailer:
    settings = get_settings()
    _guard(settings, "mailer")
    return build_mailer(settings)


@lru_cache
def _job_backend() -> JobQueue:
    return build_job_queue(get_settings())


@lru_cache
def _job_runner() -> JobRunner:
    return build_job_runner(get_settings())


def get_job_queue() -> JobQueue:
    _guard(get_settings(), "jobqueue")
    return _job_backend()


def get_job_runner() -> JobRunner:
    _guard(get_settings(), "jobqueue")
    return _job_runner()


@lru_cache
def get_realtime() -> Realtime:
    settings = get_settings()
    _guard(settings, "realtime")
    return build_realtime(settings)


def get_pdf_renderer() -> PdfRenderer:
    return UnavailablePdfRenderer()


@lru_cache
def get_access_token_codec() -> AccessTokenCodec:
    """Codec access token (ADR 0006). Staging/production tanpa rahasia yang kuat → error."""
    settings = get_settings()
    _guard(settings, "auth")
    return AccessTokenCodec(settings.auth_token_secret, settings.auth_access_token_ttl_seconds)


_DEV_KEY_ENVS = ("local", "test")


@lru_cache
def get_field_cipher() -> FieldCipher:
    """Cipher field (ADR 0007). Tidak melempar saat dibangun: staging/production tanpa kunci valid
    -> cipher yang gagal tertutup saat dipakai (login tanpa MFA tetap jalan). Lokal/test tanpa
    kunci -> kunci dev tak rahasia;
    kunci yang diisi tetapi rusak tidak pernah jatuh ke kunci dev."""
    settings = get_settings()
    raw = (
        settings.field_encryption_keys.get_secret_value() if settings.field_encryption_keys else ""
    )
    try:
        if raw:
            return FieldCipher(parse_keys(raw))
    except FieldCryptoUnavailable as exc:
        return FieldCipher.unavailable(str(exc))
    if settings.environment not in _DEV_KEY_ENVS:  # preview/staging/production: gagal tertutup
        return FieldCipher.unavailable("FIELD_ENCRYPTION_KEYS is not set")
    return FieldCipher([(DEV_KEY_ID, DEV_KEY)])
