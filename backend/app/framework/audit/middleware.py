"""Middleware ASGI murni yang mengisi `AuditContext` (ip, user agent, request id, source=api).

IP berasal dari `ip_resolver` yang disuntik `main.py` (logika `CLIENT_IP_HEADER` milik auth,
`client_ip`) — tidak ada model kepercayaan baru di sini. ASGI murni (bukan `BaseHTTPMiddleware`)
agar contextvar terlihat oleh endpoint. Request id juga dikembalikan di header `X-Request-ID`.
Aktor tidak diisi di sini: berasal dari `TenantContext`.
"""

import re
from collections.abc import Callable
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.framework.audit.context import audit_context

EXC_REQUEST_ID_ATTR = "_erp_request_id"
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
        # Disimpan di scope untuk `internal_error_response` (500 dikirim di luar middleware ini).
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        with audit_context(
            ip=self.ip_resolver(request),
            user_agent=request.headers.get("user-agent"),
            source="api",
            request_id=request_id,
        ):
            try:
                await self.app(scope, receive, send_with_id)
            except Exception as exc:
                # Traceback 500 dilog uvicorn SETELAH konteks ini ditutup → bawa request id di
                # exception agar formatter log (#154) tetap dapat mengisinya.
                exc.__dict__.setdefault(EXC_REQUEST_ID_ATTR, request_id)
                raise


async def internal_error_response(request: Request, exc: Exception) -> Response:
    """500 untuk exception tak tertangani, tetap membawa `X-Request-ID`."""
    request_id = getattr(request.state, "request_id", None)
    headers = {"X-Request-ID": request_id} if request_id else None
    return PlainTextResponse("Internal Server Error", status_code=500, headers=headers)
