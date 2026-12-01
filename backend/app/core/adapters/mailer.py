import logging
from typing import Any

import httpx

from app.core.ports.mailer import EmailMessage, MailDeliveryError, Mailer

logger = logging.getLogger("app.mailer")


def _mask(address: str) -> str:
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


class ConsoleMailer:
    """Dev: tulis ke log (hanya penerima & subjek; isi pesan tidak dicatat)."""

    async def send(self, message: EmailMessage) -> None:
        recipients = ", ".join(_mask(a) for a in message.to)
        logger.info(
            "email to=%s subject=%s", recipients, message.subject.encode("unicode_escape").decode()
        )


class MemoryMailer:
    """Test: menyimpan pesan terkirim di `sent`."""

    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.sent.append(message)


RESEND_URL = "https://api.resend.com/emails"
_RESEND_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


class ResendMailer:
    """Produksi: HTTP API Resend (`POST /emails`) lewat httpx, tanpa SDK.

    API key hanya dipakai sebagai header `Authorization`; tidak pernah dilog atau masuk pesan error.
    Error hanya memuat status HTTP/jenis kegagalan (tanpa isi respons, penerima, atau isi email).
    """

    def __init__(
        self,
        api_key: str,
        mail_from: str,
        client: httpx.AsyncClient | None = None,
        url: str = RESEND_URL,
    ) -> None:
        if not api_key or not mail_from:
            raise ValueError("RESEND_API_KEY and MAIL_FROM are required for the resend mailer")
        if "\r" in mail_from or "\n" in mail_from:
            raise ValueError("CR/LF is not allowed in MAIL_FROM")
        self._api_key = api_key
        self._from = mail_from
        self._client = client
        self._url = url

    def __repr__(self) -> str:
        return "ResendMailer(api_key=***)"

    async def send(self, message: EmailMessage) -> None:
        payload: dict[str, Any] = {
            "from": self._from,
            "to": list(message.to),
            "subject": message.subject,
            "text": message.text,
        }
        if message.html is not None:
            payload["html"] = message.html
        if message.reply_to:
            payload["reply_to"] = message.reply_to
        headers = {"Authorization": f"Bearer {self._api_key}"}
        if message.idempotency_key:
            headers["Idempotency-Key"] = message.idempotency_key
        try:
            if self._client is not None:
                response = await self._client.post(
                    self._url, json=payload, headers=headers, timeout=_RESEND_TIMEOUT
                )
            else:
                async with httpx.AsyncClient(timeout=_RESEND_TIMEOUT) as client:
                    response = await client.post(self._url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            # Jangan sertakan str(exc): URL/header bisa ikut tercetak.
            raise MailDeliveryError(f"resend transport error: {type(exc).__name__}") from None
        status = response.status_code
        if 200 <= status < 300:
            return
        # 408/409 (idempotensi sedang berjalan)/429/5xx dapat dicoba lagi; 4xx lain permanen.
        retryable = status in (408, 409, 429) or status >= 500
        raise MailDeliveryError(f"resend responded with HTTP {status}", retryable=retryable)


_a: Mailer = ConsoleMailer()
_b: Mailer = MemoryMailer()
