"""Endpoint autentikasi `/api/v1/auth/*` (ADR 0006). Controller tipis: meta request → service.

Web: access token di body (disimpan di memori SPA), refresh token di cookie `HttpOnly; Secure;
SameSite=Strict` ber-path `/api/v1/auth`. Endpoint yang membaca cookie mewajibkan header
`X-CSRF-Protection` (header kustom → lintas origin butuh preflight CORS yang tidak diizinkan).
Mobile (`client=mobile` / body `refresh_token`): refresh token di body, tanpa cookie.
"""

import ipaddress
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.ports.mailer import EmailMessage, Mailer
from app.core.ports.providers import get_access_token_codec, get_mailer
from app.core.security.tokens import AccessTokenCodec
from app.framework.errors import preferred_language
from app.modules.auth.errors import CsrfHeaderMissing, Unauthenticated
from app.modules.auth.schemas import (
    LoginRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    RefreshRequest,
    SessionOut,
    TokenResponse,
    UserOut,
)
from app.modules.auth.services import (
    AuthService,
    IssuedTokens,
    Principal,
    RequestMeta,
    ResetTicket,
)

REFRESH_COOKIE = "refresh_token"
CSRF_HEADER = "X-CSRF-Protection"

router = APIRouter(prefix="/auth", tags=["auth"])
_bearer = HTTPBearer(auto_error=False)


def get_auth_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    codec: Annotated[AccessTokenCodec, Depends(get_access_token_codec)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthService:
    return AuthService(session, codec, settings)


Service = Annotated[AuthService, Depends(get_auth_service)]


def client_ip(request: Request, settings: Settings) -> str | None:
    """IP klien: dari header proxy tepercaya (bila dikonfigurasi) atau alamat koneksi.

    Daftar ber-koma (X-Forwarded-For) → entri PALING KANAN, yaitu yang ditambahkan proxy tepercaya
    (satu hop); entri kiri dapat dikirim klien apa adanya.
    """
    raw: str | None = None
    if settings.client_ip_header:
        header = request.headers.get(settings.client_ip_header)
        raw = header.split(",")[-1].strip() if header else None
    elif request.client is not None:
        raw = request.client.host
    if not raw:
        return None
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return None


def request_meta(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> RequestMeta:
    return RequestMeta(
        ip_address=client_ip(request, settings),
        user_agent=request.headers.get("user-agent", "")[:500],
    )


Meta = Annotated[RequestMeta, Depends(request_meta)]


async def get_current_principal(
    service: Service,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    """Dependency autentikasi untuk endpoint lain (deny-by-default: tanpa token → 401)."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise Unauthenticated()
    return await service.authenticate(credentials.credentials)


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]


def _cookie_path(settings: Settings) -> str:
    return f"{settings.api_prefix}/auth"


def _token_response(
    issued: IssuedTokens, response: Response, settings: Settings, *, mobile: bool
) -> TokenResponse:
    response.headers["Cache-Control"] = "no-store"
    if mobile:
        return TokenResponse(
            access_token=issued.access_token,
            expires_in=issued.expires_in,
            refresh_token=issued.refresh_token,
            user=UserOut.model_validate(issued.user),
        )
    response.set_cookie(
        REFRESH_COOKIE,
        issued.refresh_token,
        expires=issued.refresh_expires_at,
        path=_cookie_path(settings),
        secure=True,
        httponly=True,
        samesite="strict",
    )
    return TokenResponse(
        access_token=issued.access_token,
        expires_in=issued.expires_in,
        user=UserOut.model_validate(issued.user),
    )


def _clear_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        REFRESH_COOKIE, path=_cookie_path(settings), secure=True, httponly=True, samesite="strict"
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    response: Response,
    service: Service,
    meta: Meta,
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse:
    issued = await service.login(body.email, body.password.get_secret_value(), meta)
    return _token_response(issued, response, settings, mobile=body.client == "mobile")


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    request: Request,
    response: Response,
    service: Service,
    meta: Meta,
    settings: Annotated[Settings, Depends(get_settings)],
    body: RefreshRequest | None = None,
) -> TokenResponse:
    if body is not None and body.refresh_token is not None:
        issued = await service.refresh(body.refresh_token.get_secret_value(), meta)
        return _token_response(issued, response, settings, mobile=True)
    if CSRF_HEADER not in request.headers:
        raise CsrfHeaderMissing()
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise Unauthenticated()
    issued = await service.refresh(token, meta)
    return _token_response(issued, response, settings, mobile=False)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    principal: CurrentPrincipal,
    service: Service,
    meta: Meta,
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    await service.logout(principal, meta)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_cookie(response, settings)
    return response


@router.get("/me", response_model=UserOut)
async def me(principal: CurrentPrincipal, service: Service) -> UserOut:
    return UserOut.model_validate(await service.current_user(principal))


@router.get("/sessions", response_model=list[SessionOut])
async def list_sessions(principal: CurrentPrincipal, service: Service) -> list[SessionOut]:
    return [
        SessionOut(
            id=s.id,
            created_at=s.created_at,
            last_used_at=s.last_used_at,
            expires_at=s.expires_at,
            user_agent=s.user_agent,
            ip_address=s.ip_address,
            current=s.id == principal.session_id,
        )
        for s in await service.list_sessions(principal)
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(
    session_id: UUID, principal: CurrentPrincipal, service: Service, meta: Meta
) -> Response:
    await service.revoke_session(principal, session_id, meta)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/password-reset/request", status_code=status.HTTP_202_ACCEPTED)
async def request_password_reset(
    body: PasswordResetRequest,
    request: Request,
    background: BackgroundTasks,
    service: Service,
    meta: Meta,
    mailer: Annotated[Mailer, Depends(get_mailer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Selalu 202 dengan isi sama (terdaftar atau tidak). Email dikirim setelah respons."""
    ticket = await service.request_password_reset(body.email, meta)
    if ticket is not None:
        lang = preferred_language(request.headers.get("accept-language"))
        background.add_task(mailer.send, reset_email(ticket, settings, lang))
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/password-reset/confirm", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_password_reset(
    body: PasswordResetConfirm,
    request: Request,
    background: BackgroundTasks,
    service: Service,
    meta: Meta,
    mailer: Annotated[Mailer, Depends(get_mailer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    email = await service.confirm_password_reset(
        body.token.get_secret_value(), body.new_password.get_secret_value(), meta
    )
    lang = preferred_language(request.headers.get("accept-language"))
    background.add_task(mailer.send, password_changed_email(email, settings, lang))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


_RESET_EMAIL = {
    "id": (
        "Atur ulang kata sandi {app}",
        "Kami menerima permintaan untuk mengatur ulang kata sandi akun {app} Anda.\n\n"
        "Buka tautan berikut dalam {minutes} menit:\n{link}\n\n"
        "Jika Anda tidak memintanya, abaikan email ini; kata sandi Anda tidak berubah.",
    ),
    "en": (
        "Reset your {app} password",
        "We received a request to reset the password of your {app} account.\n\n"
        "Open this link within {minutes} minutes:\n{link}\n\n"
        "If you did not request it, ignore this email; your password stays the same.",
    ),
}


_CHANGED_EMAIL = {
    "id": (
        "Kata sandi {app} Anda telah diubah",
        "Kata sandi akun {app} Anda baru saja diubah dan semua sesi login telah dikeluarkan.\n\n"
        "Jika bukan Anda yang mengubahnya, segera atur ulang kata sandi dan hubungi admin.",
    ),
    "en": (
        "Your {app} password was changed",
        "The password of your {app} account was just changed and all sessions were signed out.\n\n"
        "If this was not you, reset your password right away and contact your administrator.",
    ),
}


def password_changed_email(email: str, settings: Settings, lang: str) -> EmailMessage:
    """Pemberitahuan setelah password diubah (ASVS 2.2.3)."""
    subject, body = _CHANGED_EMAIL[lang]
    return EmailMessage(
        to=(email,),
        subject=subject.format(app=settings.app_name),
        text=body.format(app=settings.app_name),
    )


def reset_email(ticket: ResetTicket, settings: Settings, lang: str) -> EmailMessage:
    # Token di fragment (#): tidak terkirim ke server/log akses maupun header Referer.
    link = f"{settings.web_base_url.rstrip('/')}/reset-password#token={ticket.token}"
    subject, body = _RESET_EMAIL[lang]
    values = {
        "app": settings.app_name,
        "minutes": settings.auth_password_reset_ttl_minutes,
        "link": link,
    }
    return EmailMessage(
        to=(ticket.email,), subject=subject.format(**values), text=body.format(**values)
    )
