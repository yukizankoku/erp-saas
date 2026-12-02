"""Endpoint autentikasi `/api/v1/auth/*` (ADR 0006). Controller tipis: meta request → service.

Web: access token di body (disimpan di memori SPA), refresh token di cookie `HttpOnly; Secure;
SameSite=Strict` ber-path `/api/v1/auth`. Endpoint yang membaca cookie mewajibkan header
`X-CSRF-Protection` (header kustom → lintas origin butuh preflight CORS yang tidak diizinkan).
Mobile (`client=mobile` / body `refresh_token`): refresh token di body, tanpa cookie.
"""

import ipaddress
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.iam.markers import authenticated_only, public_endpoint
from app.core.ports.providers import get_access_token_codec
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


@router.post("/login", response_model=TokenResponse, dependencies=[Depends(public_endpoint)])
async def login(
    body: LoginRequest,
    response: Response,
    service: Service,
    meta: Meta,
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse:
    issued = await service.login(body.email, body.password.get_secret_value(), meta)
    return _token_response(issued, response, settings, mobile=body.client == "mobile")


@router.post("/refresh", response_model=TokenResponse, dependencies=[Depends(public_endpoint)])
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


@router.post(
    "/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(authenticated_only)]
)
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


@router.get("/me", response_model=UserOut, dependencies=[Depends(authenticated_only)])
async def me(principal: CurrentPrincipal, service: Service) -> UserOut:
    return UserOut.model_validate(await service.current_user(principal))


@router.get(
    "/sessions", response_model=list[SessionOut], dependencies=[Depends(authenticated_only)]
)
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


@router.delete(
    "/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(authenticated_only)],
)
async def revoke_session(
    session_id: UUID, principal: CurrentPrincipal, service: Service, meta: Meta
) -> Response:
    await service.revoke_session(principal, session_id, meta)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/password-reset/request",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(public_endpoint)],
)
async def request_password_reset(
    body: PasswordResetRequest, request: Request, service: Service, meta: Meta
) -> Response:
    """Selalu 202 dengan isi sama (terdaftar atau tidak). Email diantre di outbox (transaksi yang
    sama) dan dikirim terpisah, sehingga waktu respons tidak bergantung pada pengiriman."""
    lang = preferred_language(request.headers.get("accept-language"))
    await service.request_password_reset(body.email, meta, lang)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post(
    "/password-reset/confirm",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(public_endpoint)],
)
async def confirm_password_reset(
    body: PasswordResetConfirm, request: Request, service: Service, meta: Meta
) -> Response:
    lang = preferred_language(request.headers.get("accept-language"))
    await service.confirm_password_reset(
        body.token.get_secret_value(), body.new_password.get_secret_value(), meta, lang
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
