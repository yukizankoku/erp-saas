"""Unit test primitif MFA TOTP (ADR 0007) — tanpa database."""

import base64
from typing import Any
from uuid import UUID

import jwt
import pytest

from app.core.config import Settings
from app.core.ids import uuid7
from app.core.ports import providers
from app.core.security import recovery_codes, totp
from app.core.security.field_crypto import (
    DEV_KEY,
    DEV_KEY_ID,
    FieldCipher,
    FieldCryptoError,
    FieldCryptoUnavailable,
    parse_keys,
)
from app.core.security.tokens import AccessTokenCodec
from app.framework.errors import _MESSAGES
from app.modules.auth import errors
from app.modules.auth.models import User
from app.modules.auth.services import mfa_required_for

# ------------------------------------------------------------------------------------- RFC 6238

RFC_KEY = b"12345678901234567890"  # lampiran B RFC 6238 (SHA-1)
RFC_VECTORS = [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
]
RFC_SECRET = base64.b32encode(RFC_KEY).decode().rstrip("=")


@pytest.mark.parametrize(("when", "expected"), RFC_VECTORS)
def test_rfc6238_vectors(when: int, expected: str) -> None:
    assert totp.hotp(RFC_KEY, when // 30, digits=8) == expected
    # Varian 6 digit = 6 digit terakhir.
    assert totp.totp_at(RFC_SECRET, when // 30) == expected[-6:]


def test_verify_accepts_only_plus_minus_one_step() -> None:
    now = 1111111111  # langkah 37037037
    step = totp.time_step(now)
    for offset, ok in ((-2, False), (-1, True), (0, True), (1, True), (2, False)):
        code = totp.totp_at(RFC_SECRET, step + offset)
        assert (totp.verify_totp(RFC_SECRET, code, now=now) == step + offset) is ok


def test_verify_rejects_replay_of_same_or_older_step() -> None:
    now = 1111111111
    step = totp.time_step(now)
    current, previous, nxt = (totp.totp_at(RFC_SECRET, step + d) for d in (0, -1, 1))
    assert totp.verify_totp(RFC_SECRET, current, now=now, last_used_step=step - 1) == step
    assert totp.verify_totp(RFC_SECRET, current, now=now, last_used_step=step) is None
    assert totp.verify_totp(RFC_SECRET, previous, now=now, last_used_step=step) is None
    assert totp.verify_totp(RFC_SECRET, nxt, now=now, last_used_step=step) == step + 1


@pytest.mark.parametrize("bad", ["", "12345", "1234567", "abcdef", "12 34 5x", "١٢٣٤٥٦", "000000"])
def test_verify_rejects_malformed_or_wrong_codes(bad: str) -> None:
    now = 1111111111
    codes = {totp.totp_at(RFC_SECRET, totp.time_step(now) + d) for d in (-1, 0, 1)}
    assume_wrong = bad not in codes
    assert assume_wrong
    assert totp.verify_totp(RFC_SECRET, bad, now=now) is None


def test_verify_tolerates_spaces_in_code() -> None:
    now = 1111111111
    code = totp.totp_at(RFC_SECRET, totp.time_step(now))
    assert totp.verify_totp(RFC_SECRET, f"{code[:3]} {code[3:]}", now=now) is not None


def test_generated_secret_is_160_bit_base32_and_unique() -> None:
    first, second = totp.generate_secret(), totp.generate_secret()
    assert first != second and len(first) == 32 and "=" not in first
    assert len(base64.b32decode(first)) == 20


def test_provisioning_uri_has_parameters() -> None:
    uri = totp.provisioning_uri("ABCDEFGH", account="a+b@example.com", issuer="My App")
    assert uri.startswith("otpauth://totp/My%20App:a%2Bb%40example.com?")
    for part in ("secret=ABCDEFGH", "issuer=My%20App", "algorithm=SHA1", "digits=6", "period=30"):
        assert part in uri


# ------------------------------------------------------------------------------ field encryption

K0 = base64.b64encode(b"0" * 32).decode()
K1 = base64.b64encode(b"1" * 32).decode()
K2 = base64.urlsafe_b64encode(b"\xfb\xff" * 16).decode()


def test_encrypt_roundtrip_and_randomised_nonce() -> None:
    cipher = FieldCipher(parse_keys(f"k1:{K1}"))
    a = cipher.encrypt("JBSWY3DPEHPK3PXP", "ctx:1")
    b = cipher.encrypt("JBSWY3DPEHPK3PXP", "ctx:1")
    assert a != b and b"JBSWY3DP" not in a
    assert cipher.decrypt_str(a, "ctx:1") == "JBSWY3DPEHPK3PXP"
    assert a[0] == 1 and a[2 : 2 + a[1]] == b"k1"  # versi + key id


def test_wrong_aad_wrong_key_and_tampering_fail() -> None:
    cipher = FieldCipher(parse_keys(f"k1:{K1}"))
    blob = cipher.encrypt("rahasia", "ctx:1")
    with pytest.raises(FieldCryptoError):
        cipher.decrypt(blob, "ctx:2")
    with pytest.raises(FieldCryptoError):
        FieldCipher(parse_keys(f"k1:{K0}")).decrypt(blob, "ctx:1")  # kid sama, kunci beda
    with pytest.raises(FieldCryptoError):
        FieldCipher(parse_keys(f"other:{K1}")).decrypt(blob, "ctx:1")  # kid tak dikenal
    tampered = blob[:-1] + bytes([blob[-1] ^ 1])
    with pytest.raises(FieldCryptoError):
        cipher.decrypt(tampered, "ctx:1")
    for junk in (b"", b"\x01", b"\x09\x02k1" + b"x" * 40):
        with pytest.raises(FieldCryptoError):
            cipher.decrypt(junk, "ctx:1")


def test_key_rotation_old_ciphertext_decrypts_and_is_flagged() -> None:
    old = FieldCipher(parse_keys(f"k0:{K0}"))
    blob = old.encrypt("rahasia", "ctx")
    rotated = FieldCipher(parse_keys(f"k1:{K1},k0:{K0}"))  # pertama = aktif
    assert rotated.decrypt_str(blob, "ctx") == "rahasia"
    assert rotated.needs_rotation(blob)
    fresh = rotated.encrypt("rahasia", "ctx")
    assert fresh[2 : 2 + fresh[1]] == b"k1" and not rotated.needs_rotation(fresh)
    # Kunci lama dilepas → ciphertext lama tidak terbaca (gagal tertutup).
    with pytest.raises(FieldCryptoError):
        FieldCipher(parse_keys(f"k1:{K1}")).decrypt(blob, "ctx")


def test_parse_keys_accepts_urlsafe_and_rejects_bad_input_without_leaking() -> None:
    assert [k for k, _ in parse_keys(f"a:{K0}, b:{K2}")] == ["a", "b"]
    short = base64.b64encode(b"short-secret-value").decode()
    for raw in ("", "nocolon", f"a:{short}", "a:!!!notbase64!!!", f"a:{K0},a:{K1}", f"b d:{K0}"):
        with pytest.raises(FieldCryptoUnavailable) as exc:
            parse_keys(raw)
        assert short not in str(exc.value) and K0 not in str(exc.value)


def test_unavailable_cipher_fails_closed() -> None:
    cipher = FieldCipher.unavailable("not configured")
    with pytest.raises(FieldCryptoUnavailable):
        cipher.encrypt("x", "ctx")
    with pytest.raises(FieldCryptoUnavailable):
        cipher.decrypt(b"\x01\x01k" + b"x" * 40, "ctx")


def _provider(monkeypatch: pytest.MonkeyPatch, **kw: Any) -> FieldCipher:
    settings = Settings(_env_file=None, **kw)  # type: ignore[call-arg]
    monkeypatch.setattr(providers, "get_settings", lambda: settings)
    providers.get_field_cipher.cache_clear()
    try:
        return providers.get_field_cipher()
    finally:
        providers.get_field_cipher.cache_clear()


@pytest.mark.parametrize("env", ["staging", "production"])
def test_provider_fails_closed_in_guarded_envs_without_valid_keys(
    monkeypatch: pytest.MonkeyPatch, env: str
) -> None:
    for keys in (None, "garbage"):
        cipher = _provider(monkeypatch, environment=env, field_encryption_keys=keys)
        with pytest.raises(FieldCryptoUnavailable):
            cipher.encrypt("x", "ctx")
    assert "field_crypto" in providers.unsafe_reasons(Settings(_env_file=None, environment=env))  # type: ignore[call-arg]
    ok = _provider(monkeypatch, environment=env, field_encryption_keys=f"k1:{K1}")
    assert ok.decrypt_str(ok.encrypt("x", "ctx"), "ctx") == "x"


def test_provider_uses_dev_key_only_outside_guarded_envs(monkeypatch: pytest.MonkeyPatch) -> None:
    dev = _provider(monkeypatch, environment="local")
    blob = dev.encrypt("x", "ctx")
    assert blob[2 : 2 + blob[1]] == DEV_KEY_ID.encode()
    assert FieldCipher([(DEV_KEY_ID, DEV_KEY)]).decrypt_str(blob, "ctx") == "x"
    # Nilai yang diisi tetapi rusak TIDAK jatuh diam-diam ke kunci dev.
    broken = _provider(monkeypatch, environment="local", field_encryption_keys="rusak")
    with pytest.raises(FieldCryptoUnavailable):
        broken.encrypt("x", "ctx")


# ------------------------------------------------------------------------------ kode pemulihan


def test_recovery_codes_have_at_least_80_bits_and_are_unique() -> None:
    codes = recovery_codes.generate_codes()
    assert len(codes) == 10 and len(set(codes)) == 10
    for code in codes:
        assert len(code.replace("-", "")) * 5 >= 80  # 5 bit per karakter base32


def test_recovery_hash_is_normalised_and_bound_to_user() -> None:
    user_a, user_b = uuid7(), uuid7()
    code = recovery_codes.generate_code()
    h = recovery_codes.hash_code(user_a, code)
    assert len(h) == 32
    assert h == recovery_codes.hash_code(user_a, code.lower().replace("-", " "))
    assert h != recovery_codes.hash_code(user_b, code)
    assert code.encode() not in h


# ------------------------------------------------------------------------------ token & kebijakan


def test_access_token_carries_amr_and_mfa_setup_claims() -> None:
    codec = AccessTokenCodec("k" * 40, 900)
    uid, sid = uuid7(), uuid7()
    plain = codec.decode(codec.issue(uid, sid))
    assert plain.amr == ("pwd",) and plain.mfa_setup is False
    full = codec.decode(codec.issue(uid, sid, amr=("pwd", "otp")))
    assert full.amr == ("pwd", "otp")
    forced = codec.decode(codec.issue(uid, sid, mfa_setup=True))
    assert forced.mfa_setup is True and isinstance(forced.user_id, UUID)
    raw = jwt.decode(codec.issue(uid, sid, amr=("pwd", "otp")), options={"verify_signature": False})
    assert raw["amr"] == ["pwd", "otp"] and "mfa_setup" not in raw


def test_mfa_required_for_reads_user_flag() -> None:
    assert mfa_required_for(User(email="a@b.c", mfa_required=True)) is True
    assert mfa_required_for(User(email="a@b.c", mfa_required=False)) is False


def test_mfa_error_messages_exist_in_both_languages() -> None:
    codes = {
        cls.code
        for cls in vars(errors).values()
        if isinstance(cls, type) and cls.__name__.startswith(("Mfa", "InvalidMfa"))
    }
    assert len(codes) >= 8
    for code in codes:
        assert set(_MESSAGES[code]) == {"id", "en"}


# ------------------------------------------------------------------------- guard & migrasi


def test_every_authenticated_route_requires_full_principal_except_allowlist() -> None:
    from fastapi.routing import APIRoute, iter_route_contexts

    from app.main import create_app
    from app.modules.auth.controllers import get_current_principal, get_principal_allow_setup

    def calls(dependant: Any) -> set[Any]:
        out = {dependant.call}
        for sub in dependant.dependencies:
            out |= calls(sub)
        return out

    setup_ok: set[tuple[str, str]] = set()
    unauth: set[tuple[str, str]] = set()
    # Seluruh app (rute efektif dgn prefix/dependency router ter-include), bukan hanya auth.
    for route in iter_route_contexts(create_app().router.routes):
        if not isinstance(route.original_route, APIRoute):
            continue
        flat = calls(route.dependant)
        for method in route.methods or ():
            key = (method, route.path)
            if get_current_principal in flat:
                continue
            (setup_ok if get_principal_allow_setup in flat else unauth).add(key)

    p = "/api/v1/auth"
    assert setup_ok == {
        ("POST", f"{p}/logout"),
        ("GET", f"{p}/me"),
        ("PATCH", f"{p}/me"),
        ("GET", f"{p}/mfa/status"),
        ("POST", f"{p}/mfa/totp/setup"),
        ("POST", f"{p}/mfa/totp/activate"),
    }
    # Selain itu: daftar eksplisit rute tanpa principal (app-wide). Rute baru tanpa auth → gagal.
    assert unauth == {
        ("POST", f"{p}/login"),
        ("POST", f"{p}/refresh"),
        ("POST", f"{p}/mfa/verify"),
        ("POST", f"{p}/password-reset/request"),
        ("POST", f"{p}/password-reset/confirm"),
        # Dibatasi token undangan sekali pakai (#65).
        ("POST", "/api/v1/iam/invitations/lookup"),
        ("POST", "/api/v1/iam/invitations/register"),
        # Pendaftaran mandiri (#26): tertutup secara bawaan, dibatasi laju dan token sekali pakai.
        ("GET", "/api/v1/iam/signup"),
        ("POST", "/api/v1/iam/signup"),
        ("POST", "/api/v1/iam/signup/lookup"),
        ("POST", "/api/v1/iam/signup/complete"),
        ("GET", "/api/v1/health"),
        ("GET", "/api/v1/health/db"),
        ("POST", "/api/internal/email-outbox/dispatch"),
        # Dev/test saja (#161): otorisasi lewat tanda tangan HMAC pada URL.
        ("PUT", "/_local-storage/{key:path}"),
        ("GET", "/_local-storage/{key:path}"),
    }


def test_downgrade_0005_refuses_when_mfa_is_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util
    from pathlib import Path

    path = next(Path(__file__).parents[1].glob("migrations/versions/*_0005_mfa_totp.py"))
    spec = importlib.util.spec_from_file_location("mig0005", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Result:
        def __init__(self, n: int) -> None:
            self.n = n

        def scalar_one(self) -> int:
            return self.n

    class _Bind:
        def execute(self, *_: Any) -> _Result:
            return _Result(2)

    monkeypatch.setattr(module.op, "get_bind", lambda: _Bind())
    with pytest.raises(RuntimeError, match="refusing to downgrade 0005"):
        module.downgrade()
