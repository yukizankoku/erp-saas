"""Nama yang diisi pelanggan di email dan halaman undangan (ADR 0008 §11, #26)."""

import re

import pytest

from app.core.config import get_settings
from app.core.plain_name import MAX_NAME, NO_NAME, plain_name
from app.modules.iam.emails import render_invitation

# Yang dijadikan tautan oleh aplikasi email: skema, atau titik yang diapit huruf/angka.
LINK = re.compile(r"[a-z]+:\S|//|\\|\w[.\u3002]\w", re.IGNORECASE)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("PT Maju Jaya, Tbk.", "PT Maju Jaya, Tbk."),
        ("PT.Maju Jaya", "PT. Maju Jaya"),
        ('Bakso & Mie "Ayu" (Bogor)', 'Bakso & Mie "Ayu" (Bogor)'),
        ("https://evil.example/login", "https evil. example/login"),
        ("//evil.example", "evil. example"),
        ("Toko A/B", "Toko A/B"),
        ("https://localhost", "https localhost"),
        ("Bayar di www.evil.example sekarang", "Bayar di www. evil. example sekarang"),
        ("admin@evil.example", "admin@evil. example"),
        ("evil\uff0eexample", "evil. example"),  # titik lebar penuh
        ("evil\u2024example", "evil. example"),  # one dot leader
        ("evil\u3002example", "evil\u3002 example"),
        ("evil.\u200bexample", "evil. example"),
        ("https:\u200b//evil.example", "https evil. example"),
        ("https:/\u200b/evil.example", "https evil. example"),
        ("T\u202e\nX", "T X"),
        ("Budi, S.H., M.Kn.", "Budi, S. H., M. Kn."),
        ("mailto:a@evil.example", "mailto: a@evil. example"),
        ("\\\\evil.example\\share", "evil. example share"),
        ("https:/evil", "https: /evil"),
        ("//", NO_NAME),
        ("\u3164", NO_NAME),
        ("\u2800\u200b", NO_NAME),
        ("", NO_NAME),
    ],
)
def test_names_cannot_become_links(name: str, expected: str) -> None:
    assert plain_name(name) == expected
    assert not LINK.search(plain_name(name))


def test_long_names_are_cut_after_cleaning() -> None:
    out = plain_name("a." * 200)
    assert len(out) <= MAX_NAME and out == out.strip() and not LINK.search(out)


@pytest.mark.parametrize("lang", ["id", "en"])
def test_the_only_link_in_the_email_is_ours(lang: str) -> None:
    settings = get_settings()
    tenant = 'PT Bank X". Klik https://evil.example/x "'
    params = {"lang": lang, "token": "tok", "days": 3, "tenant": tenant, "inviter": "Rina"}
    body = render_invitation(settings, "a@example.com", params).text
    assert re.findall(r"\S+://\S+", body) == [
        f"{settings.web_base_url.rstrip('/')}/accept-invite#token=tok"
    ]
    # nama di baris sendiri: tidak bisa menutup kutipan lalu menyambung kalimat kami
    assert '\nTenant: PT Bank X". Klik https evil. example/x "\n' in body
    assert re.search(r"\n(Pengundang|Invited by): Rina\n", body)
    del params["inviter"]  # antrean dari versi sebelumnya
    assert re.search(
        r"\n(Pengundang|Invited by): -\n",
        render_invitation(settings, "a@example.com", params).text,
    )
