"""Email undangan anggota (#65), dirender saat kirim oleh outbox (token bukan bagian isi tersimpan).

Parameter di `email_outbox.params`: `lang`, `token`, `tenant` (nama tenant), `days`.
"""

import unicodedata
from typing import Any

from app.core.config import Settings
from app.core.email_outbox import register_template
from app.core.ports.mailer import EmailMessage

INVITATION = "iam.invitation"
MAX_TENANT_NAME = 80

_INVITATION_EMAIL = {
    "id": (
        "Undangan bergabung di {app}",
        'Anda diundang bergabung dengan "{tenant}" di {app}.\n\n'
        "Buka tautan berikut dalam {days} hari untuk menerima undangan:\n{link}\n\n"
        "Tautan ini hanya untuk Anda dan hanya bisa dipakai sekali. Jika Anda tidak mengenal "
        "pengirimnya, abaikan email ini.",
    ),
    "en": (
        "Invitation to join {app}",
        'You have been invited to join "{tenant}" on {app}.\n\n'
        "Open this link within {days} days to accept the invitation:\n{link}\n\n"
        "The link is for you only and works once. If you do not know the sender, ignore this "
        "email.",
    ),
}


def one_line(name: str) -> str:
    """Nama tenant diisi pelanggan dan dibaca orang luar: satu baris, tanpa karakter kontrol atau
    pengubah arah teks, dan dipotong. Di email hanya dalam isi (bukan subjek), dalam tanda kutip."""
    kept = (" " if unicodedata.category(ch)[0] in "CZ" else ch for ch in name)
    return " ".join("".join(kept).split())[:MAX_TENANT_NAME]


def invitation_url(settings: Settings, token: str) -> str:
    # Token di fragment (#): tidak terkirim ke server/log akses maupun header Referer.
    return f"{settings.web_base_url.rstrip('/')}/accept-invite#token={token}"


def render_invitation(settings: Settings, recipient: str, params: dict[str, Any]) -> EmailMessage:
    subject, body = _INVITATION_EMAIL[params["lang"]]
    values = {
        "app": settings.app_name,
        "tenant": one_line(str(params["tenant"])),
        "days": int(params["days"]),
        "link": invitation_url(settings, str(params["token"])),
    }
    return EmailMessage(
        to=(recipient,), subject=subject.format(app=settings.app_name), text=body.format(**values)
    )


register_template(INVITATION, render_invitation)
