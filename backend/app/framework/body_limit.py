"""Batas ukuran body HTTP, ditegakkan sebelum isinya dibaca (#370).

Penghitungannya milik Starlette (`RequestBodyLimitMiddleware`); di sini hanya batas default dan
galatnya sebagai Problem Details. Rute atau router mengganti batasnya lewat `max_body_size`.
"""

from starlette.datastructures import Headers
from starlette.middleware.body_limit import MAX_BODY_SIZE_SCOPE_KEY, RequestBodyLimitMiddleware
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.framework.errors import PROBLEM_JSON, RequestBodyTooLarge, problem_response

MIB = 1024 * 1024
MAX_BODY_BYTES = MIB
# Rute yang terbuka tanpa akun: JSON dibaca sebelum pembatas laju, dan 1 MiB kunci asing memakan
# setengah detik CPU.
PUBLIC_BODY_BYTES = 16 * 1024
# Rute yang membaca `request.stream()` sendiri, dengan batas dan galatnya sendiri (impor, foto,
# storage lokal). Plafonnya di atas ukuran lampiran, untuk rute yang lupa membatasi diri.
# Daftar rutenya dijaga `tests/test_body_limit.py`.
SELF_LIMITED = 32 * MIB


async def refuse_oversized(request: Request) -> None:
    """Dependency semua rute: tanpa ini, rute yang tidak membaca body (mis. hapus) dijalankan dulu,
    lalu Starlette menggantikan jawabannya dengan 413 padahal aksinya sudah tersimpan."""
    declared = request.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > request.scope[MAX_BODY_SIZE_SCOPE_KEY]:
        raise RequestBodyTooLarge(RequestBodyTooLarge.code)


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_body_size: int = MAX_BODY_BYTES) -> None:
        self.app = RequestBodyLimitMiddleware(app, max_body_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        replaced = False

        async def send_problem(message: Message) -> None:
            nonlocal replaced
            if message["type"] == "http.response.start" and message["status"] == 413:
                # 413 milik aplikasi sudah berbentuk problem+json; selain itu dari penghitung body.
                kind = Headers(raw=message["headers"]).get("content-type", "")
                replaced = not kind.startswith(PROBLEM_JSON)
                if replaced:
                    error = RequestBodyTooLarge(RequestBodyTooLarge.code)
                    await problem_response(error, Request(scope))(scope, receive, send)
            if not replaced:
                await send(message)

        await self.app(scope, receive, send_problem)
