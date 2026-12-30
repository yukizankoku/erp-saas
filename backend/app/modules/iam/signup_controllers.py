"""Endpoint `/api/v1/iam/signup/*` (#26, ADR 0022): publik, dibatasi laju per IP."""

from fastapi import APIRouter, Depends, Request, Response, status

from app.core.iam.markers import public_endpoint
from app.framework.body_limit import PUBLIC_BODY_BYTES
from app.framework.errors import preferred_language
from app.modules.auth.controllers import Meta
from app.modules.iam import signup
from app.modules.iam.invitation_controllers import Auth
from app.modules.iam.schemas import (
    SignupComplete,
    SignupCompleted,
    SignupOffer,
    SignupRequest,
    SignupStatus,
    SignupToken,
)

router = APIRouter(prefix="/signup", dependencies=[Depends(public_endpoint)])


def _lang(request: Request) -> str:
    return preferred_language(request.headers.get("accept-language"))


@router.get("", response_model=SignupStatus)
async def signup_status(auth: Auth) -> SignupStatus:
    return SignupStatus(open=auth.settings.signup_enabled)


@router.post("", status_code=status.HTTP_202_ACCEPTED, max_body_size=PUBLIC_BODY_BYTES)
async def request_signup(body: SignupRequest, request: Request, auth: Auth, meta: Meta) -> Response:
    """Selalu 202 dengan isi sama, baik email sudah punya akun atau belum."""
    await signup.request(auth, body.email, meta, _lang(request))
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/lookup", response_model=SignupOffer, max_body_size=PUBLIC_BODY_BYTES)
async def look_up_signup(
    body: SignupToken, auth: Auth, meta: Meta, response: Response
) -> SignupOffer:
    offer = await signup.look_up(auth, body.token.get_secret_value(), meta)
    response.headers["Cache-Control"] = "no-store"
    return SignupOffer.model_validate(offer)


@router.post(
    "/complete",
    response_model=SignupCompleted,
    status_code=status.HTTP_201_CREATED,
    max_body_size=PUBLIC_BODY_BYTES,
)
async def complete_signup(
    body: SignupComplete, request: Request, auth: Auth, meta: Meta
) -> SignupCompleted:
    """Buat akun, tenant, dan Trial 30 hari. Tanpa sesi: masuk seperti biasa."""
    tenant_id = await signup.complete(
        auth,
        body.token.get_secret_value(),
        full_name=body.full_name,
        password=body.password.get_secret_value(),
        company_name=body.company_name,
        industry=body.industry,
        meta=meta,
        lang=_lang(request),
    )
    return SignupCompleted(tenant_id=tenant_id)
