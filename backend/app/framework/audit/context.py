"""`AuditContext`: metadata request untuk audit (ADR 0010 §4). Sengaja tanpa impor SQLAlchemy.

Satu `ContextVar` berisi dataclass beku (set/reset atomik, sama seperti `TenantContext`). Diisi
`AuditContextMiddleware` per request; di luar request (job, skrip, test) nilai bawaannya
`source="system"`. Aktor default = `TenantContext.user_id`; `actor_user_id` di sini hanya dipakai
bila konteks tenant tidak membawa user (mis. event auth).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from uuid import UUID

SOURCES: tuple[str, ...] = ("ui", "api", "sync", "import", "system")
MAX_USER_AGENT = 512
MAX_REQUEST_ID = 64


MAX_IP = 45  # panjang kolom `audit_log.ip` (IPv6 teks penuh)


def sanitize_ip(value: str | None) -> str | None:
    """Buang `%scope` IPv6 dan batasi 45 karakter agar nilai aneh tak menggagalkan INSERT audit."""
    if not value:
        return None
    return value.split("%", 1)[0][:MAX_IP] or None


@dataclass(frozen=True, slots=True)
class AuditContext:
    actor_user_id: UUID | None = None
    ip: str | None = None
    user_agent: str | None = None
    source: str = "system"
    request_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ip", sanitize_ip(self.ip))
        if self.source not in SOURCES:
            raise ValueError(f"invalid audit source: {self.source!r}")


_current: ContextVar[AuditContext | None] = ContextVar("audit_context", default=None)


def get_audit_context() -> AuditContext:
    return _current.get() or AuditContext()


def truncate_user_agent(value: str | None) -> str | None:
    return value[:MAX_USER_AGENT] if value else None


@contextmanager
def audit_context(
    *,
    actor_user_id: UUID | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
    source: str | None = None,
    request_id: str | None = None,
) -> Iterator[AuditContext]:
    """Set konteks audit selama blok; field yang tidak diberikan mewarisi nilai sebelumnya."""
    base = get_audit_context()
    ctx = replace(
        base,
        actor_user_id=actor_user_id if actor_user_id is not None else base.actor_user_id,
        ip=ip if ip is not None else base.ip,
        user_agent=truncate_user_agent(user_agent) if user_agent is not None else base.user_agent,
        source=source if source is not None else base.source,
        request_id=request_id[:MAX_REQUEST_ID] if request_id is not None else base.request_id,
    )
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)
