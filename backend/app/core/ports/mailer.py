"""Port `Mailer`."""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class EmailMessage:
    to: tuple[str, ...]
    subject: str
    text: str
    html: str | None = None
    reply_to: str | None = None
    # Kunci idempotensi penyedia (mencegah email ganda saat retry setelah hasil kirim tak pasti).
    idempotency_key: str | None = None

    def __post_init__(self) -> None:
        # Cegah header injection (CRLF) pada penyedia yang merangkai header.
        for value in (*self.to, self.subject, self.reply_to or ""):
            if "\r" in value or "\n" in value:
                raise ValueError("CR/LF is not allowed in email headers")


class MailDeliveryError(RuntimeError):
    """Pengiriman gagal. `retryable=False` = penolakan permanen (mis. alamat/konfigurasi salah).

    Pesan tidak boleh memuat isi email, alamat penerima, atau kredensial.
    """

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@runtime_checkable
class Mailer(Protocol):
    async def send(self, message: EmailMessage) -> None: ...
