"""Unit test primitif autentikasi (ADR 0006) — tanpa database."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import jwt
import pytest
from argon2 import PasswordHasher

from app.core.config import Settings
from app.core.ids import uuid7
from app.core.security import passwords
from app.core.security.passwords import (
    PasswordPolicyError,
    check_password_policy,
    dummy_verify,
    hash_password,
    needs_rehash,
    rehash_password,
    verify_password,
)
from app.core.security.tokens import (
    AUDIENCE,
    AccessTokenCodec,
    InvalidAccessToken,
    hash_token,
    new_opaque_token,
)
from app.framework.errors import _MESSAGES
from app.modules.auth.controllers import client_ip
from app.modules.auth.emails import render_password_changed, render_password_reset
from app.modules.auth.services import (
    LOCKOUT_MAX_SECONDS,
    ip_rate_key,
    lockout_seconds,
    mask_email,
    normalize_email,
)

SECRET = "k" * 40
PASSWORD = "correct horse battery"


def _settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


def test_password_hash_is_argon2id_and_verifies() -> None:
    hashed = hash_password(PASSWORD)
    assert hashed.startswith("$argon2id$")
    assert PASSWORD not in hashed
    assert verify_password(hashed, PASSWORD)
    assert not verify_password(hashed, PASSWORD + "x")
    assert not verify_password(None, PASSWORD)
    assert not verify_password("not-a-hash", PASSWORD)
    assert not needs_rehash(hashed)


def test_weaker_hash_needs_rehash() -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(PASSWORD)
    assert verify_password(weak, PASSWORD)
    assert needs_rehash(weak)


@pytest.mark.parametrize("password", ["short", "x" * 11, "x" * 129])
def test_password_policy_rejects_bad_length(password: str) -> None:
    with pytest.raises(PasswordPolicyError) as exc:
        check_password_policy(password)
    assert password not in str(exc.value)


def test_password_policy_accepts_long_passphrase_without_composition_rules() -> None:
    check_password_policy("x" * 12)
    check_password_policy("semua huruf kecil saja tanpa angka")
    check_password_policy("x" * 128)


def test_access_token_roundtrip() -> None:
    codec = AccessTokenCodec(SECRET, 900)
    user, session = uuid7(), uuid7()
    claims = codec.decode(codec.issue(user, session))
    assert (claims.user_id, claims.session_id) == (user, session)
    assert claims.expires_at - datetime.now(UTC) <= timedelta(seconds=900)


def test_access_token_expired_is_rejected() -> None:
    codec = AccessTokenCodec(SECRET, 60)
    token = codec.issue(uuid7(), uuid7(), now=datetime.now(UTC) - timedelta(seconds=120))
    with pytest.raises(InvalidAccessToken):
        codec.decode(token)


def _payload(**over: Any) -> dict[str, Any]:
    now = int(datetime.now(UTC).timestamp())
    base: dict[str, Any] = {
        "sub": str(uuid7()),
        "sid": str(uuid7()),
        "typ": "access",
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 60,
    }
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


@pytest.mark.parametrize(
    "token",
    [
        jwt.encode(_payload(), "another-secret-" + "x" * 30, algorithm="HS256"),
        jwt.encode(_payload(typ="refresh"), SECRET, algorithm="HS256"),
        jwt.encode(_payload(aud="other"), SECRET, algorithm="HS256"),
        jwt.encode(_payload(sid=None), SECRET, algorithm="HS256"),
        jwt.encode(_payload(sub="not-a-uuid"), SECRET, algorithm="HS256"),
        jwt.encode(_payload(), SECRET * 2, algorithm="HS512"),
        jwt.encode(_payload(), None, algorithm="none"),  # type: ignore[arg-type]
        "garbage",
        "",
    ],
)
def test_access_token_rejects_tampered_or_foreign_tokens(token: str) -> None:
    with pytest.raises(InvalidAccessToken):
        AccessTokenCodec(SECRET, 900).decode(token)


def test_codec_rejects_short_secret_and_randomises_missing_secret() -> None:
    with pytest.raises(ValueError):
        AccessTokenCodec("short", 900)
    a, b = AccessTokenCodec(None, 900), AccessTokenCodec(None, 900)
    with pytest.raises(InvalidAccessToken):
        b.decode(a.issue(uuid7(), uuid7()))


def test_settings_cap_access_token_ttl_at_15_minutes() -> None:
    with pytest.raises(ValueError):
        _settings(auth_access_token_ttl_seconds=901)


def test_opaque_tokens_are_random_and_hashed() -> None:
    a, b = new_opaque_token(), new_opaque_token()
    assert a != b and len(a) >= 43
    assert len(hash_token(a)) == 32 and hash_token(a) != hash_token(b)


def test_lockout_is_progressive_and_capped() -> None:
    assert [lockout_seconds(n) for n in range(1, 5)] == [0, 0, 0, 0]
    assert [lockout_seconds(n) for n in range(5, 9)] == [30, 60, 120, 240]
    assert lockout_seconds(10_000) == LOCKOUT_MAX_SECONDS


def test_ip_rate_key_groups_ipv6_per_64() -> None:
    assert ip_rate_key("203.0.113.9") == "203.0.113.9"
    assert ip_rate_key("2001:db8:1:2:aaaa::1") == ip_rate_key("2001:db8:1:2:bbbb::2")
    assert ip_rate_key("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert ip_rate_key(None) == "-"


def test_rehash_skips_policy_for_verified_legacy_passwords() -> None:
    legacy = rehash_password("pendek")
    assert verify_password(legacy, "pendek")


def test_hashing_slot_fails_fast_when_full(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(passwords, "_in_flight", passwords.MAX_QUEUED_HASHES)
    with pytest.raises(passwords.HasherBusy), passwords.hashing_slot():
        pass
    monkeypatch.undo()
    with passwords.hashing_slot():
        assert passwords._in_flight == 1
    assert passwords._in_flight == 0


def test_email_helpers() -> None:
    assert normalize_email("  Budi@Example.COM ") == "budi@example.com"
    assert mask_email("budi@example.com") == "b***@example.com"
    assert mask_email("password-typed-here") == "***"


def _request(headers: dict[str, str], host: str | None = "203.0.113.9") -> Any:
    client = SimpleNamespace(host=host) if host else None
    return SimpleNamespace(headers=headers, client=client)


def test_client_ip_ignores_forwarded_headers_unless_configured() -> None:
    spoof = {"x-real-ip": "198.51.100.1", "x-forwarded-for": "198.51.100.2"}
    assert client_ip(_request(spoof), _settings()) == "203.0.113.9"
    trusted = _settings(client_ip_header="x-real-ip")
    assert client_ip(_request(spoof), trusted) == "198.51.100.1"
    assert client_ip(_request({"x-real-ip": "not-an-ip"}), trusted) is None
    assert client_ip(_request({}), trusted) is None
    xff = _settings(client_ip_header="x-forwarded-for")
    # Entri paling kanan = yang ditambahkan proxy tepercaya; entri kiri bisa dipalsukan klien.
    assert client_ip(_request({"x-forwarded-for": "6.6.6.6, 2001:db8::1"}), xff) == "2001:db8::1"


@pytest.mark.parametrize("lang", ["id", "en"])
def test_reset_email_puts_token_in_fragment(lang: str) -> None:
    params = {"token": "tok123", "lang": lang, "minutes": 30}
    message = render_password_reset(
        _settings(web_base_url="https://app.example/"), "a@example.com", params
    )
    assert message.to == ("a@example.com",)
    assert "https://app.example/reset-password#token=tok123" in message.text
    assert "?" not in message.text.split("reset-password")[1].split("\n")[0]


@pytest.mark.parametrize(("lang", "phrase"), [("id", "dua langkah"), ("en", "Two-step")])
def test_changed_email_mentions_mfa_only_when_it_was_removed(lang: str, phrase: str) -> None:
    def body(**params: Any) -> str:
        return render_password_changed(_settings(), "a@example.com", {"lang": lang} | params).text

    assert phrase in body(mfa_removed=True)
    assert phrase not in body(mfa_removed=False) and phrase not in body()


def test_auth_error_messages_exist_in_both_languages() -> None:
    codes = [c for c in _MESSAGES if c.startswith("auth.")]
    assert len(codes) >= 6
    for code in codes:
        assert set(_MESSAGES[code]) == {"id", "en"}


def test_uuid_claims_are_uuid_objects() -> None:
    codec = AccessTokenCodec(SECRET, 900)
    claims = codec.decode(codec.issue(uuid7(), uuid7()))
    assert isinstance(claims.user_id, UUID) and isinstance(claims.session_id, UUID)


def test_lone_surrogates_never_match_and_never_crash() -> None:
    """`"\\ud800"` di JSON menjadi surrogate Python yang tidak bisa di-encode UTF-8."""
    bad = "\ud800" * 12
    with pytest.raises(PasswordPolicyError):
        hash_password(bad)
    assert verify_password(hash_password("kata sandi yang panjang"), bad) is False
    assert verify_password(None, bad) is False
    dummy_verify(bad)
    assert len(hash_token("\ud800")) == 32
