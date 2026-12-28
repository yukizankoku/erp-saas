"""Hash password Argon2id & kebijakan password (CORE-IAM-02, PRD §10.2, ADR 0006 §2).

Parameter = profil default argon2-cffi (RFC 9106 "low memory": t=3, m=64 MiB, p=4). Hash lama
dengan parameter lebih lemah di-rehash otomatis saat login berhasil (`needs_rehash`).
Kebijakan berbasis panjang (ASVS 2.1.1/2.1.2): 12 s.d. 128 karakter, tanpa aturan komposisi & tanpa
rotasi paksa. Password tidak pernah dicatat, dikembalikan API, atau disertakan di pesan error.
"""

import asyncio
import contextlib
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128

_hasher = PasswordHasher()  # type=Argon2id (default)

# Hash tiruan untuk menyamakan waktu respons saat email tidak terdaftar (anti user enumeration).
_DUMMY_HASH = _hasher.hash("dummy-password-for-timing-equalisation")


# Argon2 (64 MiB/hash) berjalan di executor kecil milik sendiri: memori & CPU per proses terbatas,
# event loop tidak terblokir. Antrean penuh → `HasherBusy` (gagal cepat, bukan antre tanpa batas).
MAX_PARALLEL_HASHES = 4
MAX_QUEUED_HASHES = 32
_executor = ThreadPoolExecutor(max_workers=MAX_PARALLEL_HASHES, thread_name_prefix="argon2")
_in_flight = 0


class PasswordPolicyError(ValueError):
    """Password tidak memenuhi kebijakan panjang."""


class HasherBusy(RuntimeError):
    """Terlalu banyak hash/verifikasi Argon2 yang sedang berjalan atau mengantre di proses ini."""


@contextlib.contextmanager
def hashing_slot() -> Iterator[None]:
    """Pesan satu slot Argon2 sebelum pekerjaan dimulai; penuh → `HasherBusy`.

    Penghitung hanya diubah dari thread event loop (tanpa `await` antara cek & tambah).
    """
    global _in_flight
    if _in_flight >= MAX_QUEUED_HASHES:
        raise HasherBusy()
    _in_flight += 1
    try:
        yield
    finally:
        _in_flight -= 1


async def run_in_hasher[T](fn: Callable[..., T], *args: object) -> T:
    """Jalankan fungsi hash/verifikasi di executor Argon2 (pemanggil memegang `hashing_slot`)."""
    return await asyncio.get_running_loop().run_in_executor(_executor, fn, *args)


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")
    if not _encodable(password):
        raise PasswordPolicyError("password contains invalid unicode text")


def _encodable(password: str) -> bool:
    """False untuk surrogate tak berpasangan (`"\\ud800"` di JSON): Argon2 menerima UTF-8 saja."""
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def hash_password(password: str) -> str:
    check_password_policy(password)
    return _hasher.hash(password)


def rehash_password(password: str) -> str:
    """Hash ulang password yang SUDAH terverifikasi (tanpa cek kebijakan: password lama sah)."""
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """True bila cocok. Akun tanpa password (`None`) tetap menghabiskan waktu verifikasi."""
    # Yang tidak bisa di-encode tidak pernah tersimpan sebagai kata sandi.
    if password_hash is None or not _encodable(password):
        _burn(password)
        return False
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except (InvalidHashError, VerificationError):
        return False


def dummy_verify(password: str) -> None:
    """Jalankan satu verifikasi Argon2id yang pasti gagal (jalur email tidak dikenal)."""
    _burn(password)


def needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def _burn(password: str) -> None:
    """Satu verifikasi yang pasti gagal. Tidak pernah melempar: galat di sini tetapi tidak di
    `verify_password` akan membedakan email terdaftar dari yang tidak."""
    if not _encodable(password):
        password = ""
    with contextlib.suppress(VerificationError):
        _hasher.verify(_DUMMY_HASH, password)
