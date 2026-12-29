"""Template email autentikasi, dirender saat kirim oleh outbox (token tidak tersimpan sebagai isi).

Parameter yang disimpan di `email_outbox.params`: `lang`; untuk reset `token` + `minutes`; untuk
pemberitahuan `mfa_removed`.
"""

from typing import Any

from app.core.config import Settings
from app.core.email_outbox import register_template
from app.core.ports.mailer import EmailMessage

PASSWORD_RESET = "auth.password_reset"  # noqa: S105 - nama template, bukan secret
PASSWORD_CHANGED = "auth.password_changed"  # noqa: S105
CHANGED_NOTICE_TTL_HOURS = 24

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

_MFA_REMOVED = {
    "id": "\n\nVerifikasi dua langkah yang terpasang di akun ini ikut dilepas, karena baru "
    "sekarang terbukti bahwa alamat email ini milik Anda. Pasang lagi setelah masuk.",
    "en": "\n\nTwo-step verification on this account was removed, because this is the first proof "
    "that the email address is yours. Set it up again after signing in.",
}


def _lang(params: dict[str, Any]) -> str:
    lang = params.get("lang", "id")
    if lang not in _RESET_EMAIL:
        raise ValueError("unsupported language")
    return str(lang)


def render_password_reset(
    settings: Settings, recipient: str, params: dict[str, Any]
) -> EmailMessage:
    # Token di fragment (#): tidak terkirim ke server/log akses maupun header Referer.
    link = f"{settings.web_base_url.rstrip('/')}/reset-password#token={params['token']}"
    subject, body = _RESET_EMAIL[_lang(params)]
    values = {"app": settings.app_name, "minutes": int(params["minutes"]), "link": link}
    return EmailMessage(
        to=(recipient,), subject=subject.format(**values), text=body.format(**values)
    )


def render_password_changed(
    settings: Settings, recipient: str, params: dict[str, Any]
) -> EmailMessage:
    """Pemberitahuan setelah password diubah (ASVS 2.2.3)."""
    lang = _lang(params)
    subject, body = _CHANGED_EMAIL[lang]
    text = body.format(app=settings.app_name)
    if params.get("mfa_removed"):  # tidak ada di email yang diantre sebelum #289
        text += _MFA_REMOVED[lang]
    return EmailMessage(to=(recipient,), subject=subject.format(app=settings.app_name), text=text)


register_template(PASSWORD_RESET, render_password_reset)
register_template(PASSWORD_CHANGED, render_password_changed)
