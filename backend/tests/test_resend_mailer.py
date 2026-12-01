"""Adapter `ResendMailer` (HTTP di-mock) dan pemilihan backend email (#59)."""

import json
from typing import Any

import httpx
import pytest

from app.core.adapters.mailer import ResendMailer
from app.core.config import Settings
from app.core.ports.mailer import EmailMessage, MailDeliveryError, Mailer
from app.core.ports.providers import (
    UnknownBackendError,
    build_mailer,
    unsafe_reasons,
)

KEY = "re_" + "k" * 24  # nilai palsu dirakit saat runtime (bukan secret)
MESSAGE = EmailMessage(
    to=("alice@example.com",),
    subject="Hello",
    text="body",
    html="<p>body</p>",
    reply_to="help@example.com",
    idempotency_key="email-outbox-1",
)


def _mailer(handler: Any) -> ResendMailer:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ResendMailer(KEY, "App <no-reply@example.com>", client=client)


def _settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


def test_resend_mailer_satisfies_port() -> None:
    assert isinstance(ResendMailer(KEY, "a@example.com"), Mailer)


async def test_send_posts_expected_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "abc"})

    await _mailer(handler).send(MESSAGE)
    (request,) = seen
    assert request.method == "POST" and str(request.url) == "https://api.resend.com/emails"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["idempotency-key"] == "email-outbox-1"
    assert json.loads(request.content) == {
        "from": "App <no-reply@example.com>",
        "to": ["alice@example.com"],
        "subject": "Hello",
        "text": "body",
        "html": "<p>body</p>",
        "reply_to": "help@example.com",
    }


@pytest.mark.parametrize(("status", "retryable"), [(429, True), (500, True), (503, True)])
async def test_transient_http_errors_are_retryable(status: int, retryable: bool) -> None:
    mailer = _mailer(lambda r: httpx.Response(status, json={"message": "alice@example.com " + KEY}))
    with pytest.raises(MailDeliveryError) as info:
        await mailer.send(MESSAGE)
    assert info.value.retryable is retryable
    # Pesan error: hanya status; tanpa isi respons, alamat, atau API key.
    assert str(info.value) == f"resend responded with HTTP {status}"


@pytest.mark.parametrize("status", [400, 401, 403, 422])
async def test_permanent_http_errors_are_not_retryable(status: int) -> None:
    mailer = _mailer(lambda r: httpx.Response(status, json={}))
    with pytest.raises(MailDeliveryError) as info:
        await mailer.send(MESSAGE)
    assert info.value.retryable is False


async def test_transport_error_is_retryable_and_hides_details() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {request.url} {KEY}")

    with pytest.raises(MailDeliveryError) as info:
        await _mailer(handler).send(MESSAGE)
    assert info.value.retryable is True
    assert KEY not in str(info.value) and "api.resend.com" not in str(info.value)


def test_api_key_not_in_repr_and_inputs_validated() -> None:
    assert KEY not in repr(ResendMailer(KEY, "a@example.com"))
    with pytest.raises(ValueError):
        ResendMailer("", "a@example.com")
    with pytest.raises(ValueError):
        ResendMailer(KEY, "")
    with pytest.raises(ValueError):
        ResendMailer(KEY, "a@example.com\r\nBcc: x@example.com")


def test_build_mailer_resend() -> None:
    s = _settings(mailer_backend="resend", resend_api_key=KEY, mail_from="a@example.com")
    assert isinstance(build_mailer(s), ResendMailer)
    assert KEY not in repr(s)  # SecretStr
    with pytest.raises(ValueError):
        build_mailer(_settings(mailer_backend="resend"))
    with pytest.raises(UnknownBackendError):
        build_mailer(_settings(mailer_backend="smtp"))


@pytest.mark.parametrize("env", ["staging", "production"])
def test_guarded_envs_only_accept_configured_resend(env: str) -> None:
    for backend in ("console", "memory", "smtp"):
        assert "mailer" in unsafe_reasons(_settings(environment=env, mailer_backend=backend))
    missing = unsafe_reasons(_settings(environment=env, mailer_backend="resend"))
    assert "RESEND_API_KEY" in missing["mailer"]
    ok = _settings(environment=env, mailer_backend="resend", resend_api_key=KEY, mail_from="a@e.co")
    assert "mailer" not in unsafe_reasons(ok)
    assert KEY not in "".join(unsafe_reasons(ok).values())
    assert unsafe_reasons(_settings(environment="local", mailer_backend="console")) == {}
