"""Email undangan (#65) dan pendaftaran (#26), dirender saat kirim oleh outbox (token bukan bagian
isi tersimpan).

Parameter undangan di `email_outbox.params`: `lang`, `token`, `tenant` (nama tenant), `days`,
`inviter` (nama pengirim; tidak ada pada antrean lama). Pendaftaran: `lang`, serta `token` + `hours`
untuk tautannya; tidak ada isian pengunjung di dalamnya, karena alamatnya belum terbukti miliknya.
"""

from typing import Any

from app.core.config import Settings
from app.core.email_outbox import register_template
from app.core.plain_name import plain_name
from app.core.ports.mailer import EmailMessage

INVITATION = "iam.invitation"
SIGNUP_LINK = "iam.signup_link"
SIGNUP_EXISTING = "iam.signup_existing"

_INVITATION_EMAIL = {
    "id": (
        "Undangan bergabung di {app}",
        "Anda diundang bergabung di {app}.\n\nTenant: {tenant}\nPengundang: {inviter}\n\n"
        "Buka tautan berikut dalam {days} hari untuk menerima undangan:\n{link}\n\n"
        "Tautan ini hanya untuk Anda dan hanya bisa dipakai sekali. Jika Anda tidak mengenal "
        "pengundangnya, abaikan email ini.",
    ),
    "en": (
        "Invitation to join {app}",
        "You have been invited to join {app}.\n\nTenant: {tenant}\nInvited by: {inviter}\n\n"
        "Open this link within {days} days to accept the invitation:\n{link}\n\n"
        "The link is for you only and works once. If you do not know the person who invited you, "
        "ignore this email.",
    ),
}


_SIGNUP_EMAIL = {
    "id": (
        "Lanjutkan pendaftaran {app}",
        "Buka tautan berikut dalam {hours} jam untuk membuat akun dan perusahaan Anda di {app}:\n"
        "{link}\n\nTautan ini hanya bisa dipakai sekali. Jika Anda tidak mendaftar, abaikan email "
        "ini; tidak ada akun yang dibuat.",
    ),
    "en": (
        "Finish signing up for {app}",
        "Open this link within {hours} hours to create your account and company in {app}:\n"
        "{link}\n\nThe link works once. If you did not sign up, ignore this email; no account is "
        "created.",
    ),
}

_EXISTING_EMAIL = {
    "id": (
        "Anda sudah punya akun {app}",
        "Seseorang, mungkin Anda, mencoba mendaftar di {app} dengan alamat email ini. Alamat ini "
        "sudah punya akun, jadi Anda cukup masuk:\n{link}\n\nJika lupa kata sandi, atur ulang dari "
        "halaman masuk. Jika bukan Anda yang mendaftar, abaikan email ini; akun Anda tetap sama.",
    ),
    "en": (
        "You already have a {app} account",
        "Someone, maybe you, tried to sign up for {app} with this email address. It already has an "
        "account, so just sign in:\n{link}\n\nIf you forgot your password, reset it from the "
        "sign-in page. If this was not you, ignore this email; your account has not changed.",
    ),
}


def invitation_url(settings: Settings, token: str) -> str:
    # Token di fragment (#): tidak terkirim ke server/log akses maupun header Referer.
    return f"{settings.web_base_url.rstrip('/')}/accept-invite#token={token}"


def render_invitation(settings: Settings, recipient: str, params: dict[str, Any]) -> EmailMessage:
    subject, body = _INVITATION_EMAIL[params["lang"]]
    values = {
        "app": settings.app_name,
        "tenant": plain_name(str(params["tenant"])),
        "inviter": plain_name(str(params.get("inviter") or "")),
        "days": int(params["days"]),
        "link": invitation_url(settings, str(params["token"])),
    }
    return EmailMessage(
        to=(recipient,), subject=subject.format(app=settings.app_name), text=body.format(**values)
    )


def render_signup_link(settings: Settings, recipient: str, params: dict[str, Any]) -> EmailMessage:
    subject, body = _SIGNUP_EMAIL[params["lang"]]
    link = f"{settings.web_base_url.rstrip('/')}/signup#token={params['token']}"
    text = body.format(app=settings.app_name, hours=int(params["hours"]), link=link)
    return EmailMessage(to=(recipient,), subject=subject.format(app=settings.app_name), text=text)


def render_signup_existing(
    settings: Settings, recipient: str, params: dict[str, Any]
) -> EmailMessage:
    subject, body = _EXISTING_EMAIL[params["lang"]]
    text = body.format(app=settings.app_name, link=f"{settings.web_base_url.rstrip('/')}/login")
    return EmailMessage(to=(recipient,), subject=subject.format(app=settings.app_name), text=text)


register_template(INVITATION, render_invitation, yields=True)
register_template(SIGNUP_LINK, render_signup_link, yields=True)
register_template(SIGNUP_EXISTING, render_signup_existing, yields=True)
