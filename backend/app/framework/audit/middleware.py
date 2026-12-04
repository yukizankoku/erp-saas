"""Middleware ASGI murni yang mengisi `AuditContext` (ip, user agent, request id, source=api).

IP berasal dari `ip_resolver` yang disuntik `main.py` (logika `CLIENT_IP_HEADER` milik auth,
`client_ip`) — tidak ada model kepercayaan baru di sini. ASGI murni (bukan `BaseHTTPMiddleware`)
agar contextvar terlihat oleh endpoint. Aktor tidak diisi di sini: berasal dari `TenantContext`.
"""

import re
from collections.abc import Callable
from uuid import uuid4

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.framework.audit.context import audit_context

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
IpResolver = Callable[[Request], str | None]


class AuditContextMiddleware:
    def __init__(self, app: ASGIApp, ip_resolver: IpResolver) -> None:
        self.app = app
        self.ip_resolver = ip_resolver

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _REQUEST_ID_RE.fullmatch(incoming) else uuid4().hex
        with audit_context(
            ip=self.ip_resolver(request),
            user_agent=request.headers.get("user-agent"),
            source="api",
            request_id=request_id,
        ):
            await self.app(scope, receive, send)
