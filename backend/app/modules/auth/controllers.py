"""Endpoint autentikasi `/api/v1/auth/*` (ADR 0006). Controller tipis: meta request → service.

Web: access token di body (disimpan di memori SPA), refresh token di cookie `HttpOnly; Secure;
SameSite=Strict` ber-path `/api/v1/auth`. Endpoint yang membaca cookie mewajibkan header
`X-CSRF-Protection` (header kustom → lintas origin butuh preflight CORS yang tidak diizinkan).
Mobile (`client=mobile` / body `refresh_token`): refresh token di body, tanpa cookie.
"""

import asyncio
import ipaddress
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.iam.markers import authenticated_only, public_endpoint
from app.core.ports.providers import get_access_token_codec, get_field_cipher
from app.core.security.field_crypto import FieldCipher
from app.core.security.tokens import AccessTokenCodec
from app.framework.body_limit import PUBLIC_BODY_BYTES, SELF_LIMITED
from app.framework.errors import preferred_language
from app.modules.auth import jobs as _jobs  # noqa: F401  (mendaftarkan job auth.*)
from app.modules.auth.errors import (
    CsrfHeaderMissing,
    MfaSetupRequired,
    PhotoInvalid,
    PhotoTooLarge,
    Unauthenticated,
)
from app.modules.auth.mfa_service import MfaService
from app.modules.auth.photos import MAX_PHOTO_BYTES, photo_response
from app.modules.auth.ports import TenantAccessPort, get_tenant_access
from app.modules.auth.schemas import (
    AccessTokenResponse,
    LoginRequest,
    MfaActivateRequest,
    MfaActivateResponse,
    MfaChallengeResponse,
    MfaReauthRequest,
    MfaRecoveryCodesResponse,
    MfaSetupRequest,
    MfaSetupResponse,
    MfaStatusResponse,
    MfaVerifyRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    RefreshRequest,
    RevokedSessionsResponse,
    SessionOut,
    SwitchTenantRequest,
    TenantOut,
    TokenResponse,
    UserOut,
    UserProfileUpdate,
)
from app.modules.auth.services import (
    PHOTO_PER_USER,
    IssuedTokens,
    MfaChallengeIssued,
    Principal,
    RequestMeta,
    read_photo,
)

REFRESH_COOKIE = "refresh_token"
CSRF_HEADER = "X-CSRF-Protection"

PHOTO_UPLOAD_SECONDS = 10
_JPEG: dict[str, Any] = {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}
PHOTO_BODY: dict[str, Any] = {"requestBody": {"required": True, "content": _JPEG}}
PHOTO_CONTENT: dict[int | str, dict[str, Any]] = {200: {"content": _JPEG}}

router = APIRouter(prefix="/auth", tags=["auth"], max_body_size=PUBLIC_BODY_BYTES)
_bearer = HTTPBearer(auto_error=False)


def get_auth_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    codec: Annotated[AccessTokenCodec, Depends(get_access_token_codec)],
    settings: Annotated[Settings, Depends(get_settings)],
    cipher: Annotated[FieldCipher, Depends(get_field_cipher)],
    tenant_access: Annotated[TenantAccessPort | None, Depends(get_tenant_access)],
) -> MfaService:
    return MfaService(session, codec, settings, cipher, tenant_access=tenant_access)


Service = Annotated[MfaService, Depends(get_auth_service)]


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


async def get_principal_allow_setup(
    service: Service,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    """Autentikasi saja (tanpa 403 pendaftaran MFA). Hanya untuk endpoint yang boleh dipakai user
    yang wajib-MFA tetapi belum mendaftar: pendaftaran MFA, status, logout, `me`."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise Unauthenticated()
    return await service.authenticate(credentials.credentials)


async def get_current_principal(
    principal: Annotated[Principal, Depends(get_principal_allow_setup)],
) -> Principal:
    """Dependency autentikasi untuk endpoint lain (deny-by-default: tanpa token → 401). User yang
    wajib-MFA tetapi belum mendaftar → 403 `auth.mfa_setup_required` (ADR 0007)."""
    if principal.mfa_setup_required:
        raise MfaSetupRequired()
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]
SetupPrincipal = Annotated[Principal, Depends(get_principal_allow_setup)]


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


@router.post(
    "/login",
    response_model=TokenResponse | MfaChallengeResponse,
    dependencies=[Depends(public_endpoint)],
)
async def login(
    body: LoginRequest,
    response: Response,
    service: Service,
    meta: Meta,
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse | MfaChallengeResponse:
    issued = await service.login(
        body.email,
        body.password.get_secret_value(),
        meta,
        client=body.client,
        tenant_id=body.tenant_id,
    )
    if isinstance(issued, MfaChallengeIssued):
        response.headers["Cache-Control"] = "no-store"
        return MfaChallengeResponse(mfa_token=issued.token, expires_in=issued.expires_in)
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
    principal: SetupPrincipal,
    service: Service,
    meta: Meta,
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    await service.logout(principal, meta)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_cookie(response, settings)
    return response


@router.get("/me", response_model=UserOut, dependencies=[Depends(authenticated_only)])
async def me(principal: SetupPrincipal, service: Service) -> UserOut:
    return UserOut.model_validate(await service.current_user(principal))


@router.patch("/me", response_model=UserOut, dependencies=[Depends(authenticated_only)])
async def update_me(
    body: UserProfileUpdate, principal: SetupPrincipal, service: Service, meta: Meta
) -> UserOut:
    """Ubah profil sendiri (nama, bahasa, zona waktu); tanpa parameter id → hanya diri sendiri."""
    user = await service.update_profile(principal, body.model_dump(exclude_unset=True), meta)
    return UserOut.model_validate(user)


async def _photo_body(request: Request) -> bytes:
    """Body mentah, dihentikan begitu melewati batas atau terlalu lama."""
    data = bytearray()
    try:
        async with asyncio.timeout(PHOTO_UPLOAD_SECONDS):
            async for chunk in request.stream():
                data += chunk
                if len(data) > MAX_PHOTO_BYTES:
                    raise PhotoTooLarge()
    except (TimeoutError, ClientDisconnect):
        raise PhotoInvalid() from None
    return bytes(data)


@router.get(
    "/me/photo", response_class=Response, responses=PHOTO_CONTENT,
    dependencies=[Depends(authenticated_only)],
)  # fmt: skip
async def my_photo(principal: CurrentPrincipal, service: Service) -> Response:
    return photo_response(await read_photo(service.session, principal.user_id))


@router.put(
    "/me/photo", response_model=UserOut, openapi_extra=PHOTO_BODY, max_body_size=SELF_LIMITED,
    dependencies=[Depends(authenticated_only)],
)  # fmt: skip
async def set_my_photo(
    request: Request, principal: CurrentPrincipal, service: Service, meta: Meta
) -> UserOut:
    """Pasang/ganti foto profil sendiri: JPEG ≤ 100 KB dan ≤ 512 px per sisi (body mentah)."""
    # Dihitung dan di-commit sebelum body dibaca: kiriman lambat tidak menahan koneksi database.
    await service.enforce_rate("photo-user", str(principal.user_id), PHOTO_PER_USER)
    user = await service.set_photo(principal, await _photo_body(request), meta)
    return UserOut.model_validate(user)


@router.delete("/me/photo", response_model=UserOut, dependencies=[Depends(authenticated_only)])
async def remove_my_photo(principal: CurrentPrincipal, service: Service, meta: Meta) -> UserOut:
    return UserOut.model_validate(await service.remove_photo(principal, meta))


@router.post(
    "/switch-tenant", response_model=AccessTokenResponse, dependencies=[Depends(authenticated_only)]
)
async def switch_tenant(
    body: SwitchTenantRequest, principal: CurrentPrincipal, response: Response,
    service: Service, meta: Meta,
) -> AccessTokenResponse:  # fmt: skip
    """Pindah tenant aktif sesi: cek keanggotaan aktif lalu terbitkan access token ber-`tid`."""
    token, expires_in = await service.switch_tenant(principal, body.tenant_id, meta)
    response.headers["Cache-Control"] = "no-store"
    return AccessTokenResponse(access_token=token, expires_in=expires_in)


@router.get("/tenants", response_model=list[TenantOut], dependencies=[Depends(authenticated_only)])
async def list_tenants(principal: CurrentPrincipal, service: Service) -> list[TenantOut]:
    """Tenant (keanggotaan aktif) milik user sendiri; tidak butuh tenant aktif."""
    return [
        TenantOut(tenant_id=t.tenant_id, name=t.name) for t in await service.list_tenants(principal)
    ]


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


@router.post(
    "/sessions/revoke-others",
    response_model=RevokedSessionsResponse,
    dependencies=[Depends(authenticated_only)],
)
async def revoke_other_sessions(
    principal: CurrentPrincipal, service: Service, meta: Meta
) -> RevokedSessionsResponse:
    """Cabut semua sesi sendiri selain sesi yang sedang dipakai."""
    return RevokedSessionsResponse(revoked=await service.revoke_other_sessions(principal, meta))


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


# ----------------------------------------------------------------------------------- MFA (ADR 0007)


@router.post("/mfa/verify", response_model=TokenResponse, dependencies=[Depends(public_endpoint)])
async def mfa_verify(
    body: MfaVerifyRequest,
    response: Response,
    service: Service,
    meta: Meta,
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse:
    issued = await service.verify(
        body.mfa_token.get_secret_value(),
        body.code.get_secret_value() if body.code else None,
        body.recovery_code.get_secret_value() if body.recovery_code else None,
        meta,
    )
    return _token_response(issued, response, settings, mobile=issued.client == "mobile")


@router.get(
    "/mfa/status", response_model=MfaStatusResponse, dependencies=[Depends(authenticated_only)]
)
async def mfa_status(principal: SetupPrincipal, service: Service) -> MfaStatusResponse:
    return MfaStatusResponse.model_validate(await service.status(principal))


@router.post(
    "/mfa/totp/setup",
    response_model=MfaSetupResponse,
    dependencies=[Depends(authenticated_only)],
)
async def mfa_totp_setup(
    body: MfaSetupRequest,
    principal: SetupPrincipal,
    response: Response,
    service: Service,
    meta: Meta,
) -> MfaSetupResponse:
    secret, uri = await service.setup(principal, body.password.get_secret_value(), meta)
    response.headers["Cache-Control"] = "no-store"
    return MfaSetupResponse(secret=secret, otpauth_uri=uri)


@router.post(
    "/mfa/totp/activate",
    response_model=MfaActivateResponse,
    dependencies=[Depends(authenticated_only)],
)
async def mfa_totp_activate(
    body: MfaActivateRequest,
    principal: SetupPrincipal,
    response: Response,
    service: Service,
    meta: Meta,
) -> MfaActivateResponse:
    codes, access_token = await service.activate(
        principal, body.password.get_secret_value(), body.code.get_secret_value(), meta
    )
    response.headers["Cache-Control"] = "no-store"
    return MfaActivateResponse(
        recovery_codes=codes, access_token=access_token, expires_in=service.codec.ttl_seconds
    )


@router.post(
    "/mfa/totp/disable",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(authenticated_only)],
)
async def mfa_totp_disable(
    body: MfaReauthRequest, principal: CurrentPrincipal, service: Service, meta: Meta
) -> Response:
    await service.disable(
        principal,
        body.password.get_secret_value(),
        body.code.get_secret_value() if body.code else None,
        body.recovery_code.get_secret_value() if body.recovery_code else None,
        meta,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/mfa/recovery-codes/regenerate",
    response_model=MfaRecoveryCodesResponse,
    dependencies=[Depends(authenticated_only)],
)
async def mfa_regenerate_recovery_codes(
    body: MfaReauthRequest,
    principal: CurrentPrincipal,
    response: Response,
    service: Service,
    meta: Meta,
) -> MfaRecoveryCodesResponse:
    codes = await service.regenerate_recovery_codes(
        principal,
        body.password.get_secret_value(),
        body.code.get_secret_value() if body.code else None,
        body.recovery_code.get_secret_value() if body.recovery_code else None,
        meta,
    )
    response.headers["Cache-Control"] = "no-store"
    return MfaRecoveryCodesResponse(recovery_codes=codes)
