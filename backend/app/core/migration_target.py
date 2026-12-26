"""Database tujuan migrasi Alembic (dipakai `migrations/env.py`).

URL migrasi **hanya** berasal dari (urutan prioritas):
1. koneksi milik pemanggil (`config.attributes["connection"]`, ditangani langsung di env.py);
2. `alembic -x db_url=...`;
3. env var **proses**: `DATABASE_URL_UNPOOLED` → `DATABASE_URL_DIRECT` → `DATABASE_URL`.

Sengaja tidak memakai `Settings`: Settings juga membaca `.env.local` (hasil `neon env pull`, berisi
koneksi Neon) sehingga migrasi bisa diam-diam menuju Neon walau proses meng-export `DATABASE_URL`
lokal. Migrasi ke Neon wajib eksplisit: `set -a; . ../.env.local; set +a` (lihat backend/README.md).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.dialects.postgresql.asyncpg import dialect as asyncpg_dialect
from sqlalchemy.engine import make_url

from app.core.db import to_async_url

MIGRATION_ENV_VARS = ("DATABASE_URL_UNPOOLED", "DATABASE_URL_DIRECT", "DATABASE_URL")
X_ARG_NAME = "db_url"
_DEFAULT_PORT = 5432
_UNKNOWN_TARGET = "tujuan tidak dapat dibaca"


@dataclass(frozen=True, slots=True)
class MigrationTarget:
    url: str
    source: str  # mis. "-x db_url" atau nama environment variable

    def __repr__(self) -> str:  # jangan pernah menampilkan password lewat repr/log
        return f"MigrationTarget({describe_target(self.url)}, source={self.source!r})"


def select_migration_target(
    environ: Mapping[str, str], x_args: Mapping[str, str]
) -> MigrationTarget:
    """Pilih URL migrasi dari `-x db_url` lalu env proses; nilai kosong dianggap tidak di-set."""
    url = x_args.get(X_ARG_NAME, "").strip()
    if url:
        return MigrationTarget(url=url, source=f"-x {X_ARG_NAME}")
    for name in MIGRATION_ENV_VARS:
        value = environ.get(name, "").strip()
        if value:
            return MigrationTarget(url=value, source=name)
    raise RuntimeError(
        "URL migrasi tidak ditemukan: export salah satu dari "
        f"{', '.join(MIGRATION_ENV_VARS)} atau jalankan `alembic -x {X_ARG_NAME}=...` "
        "(.env/.env.local sengaja tidak dibaca)"
    )


def describe_target(url: str) -> str:
    """Ringkasan tujuan tanpa password: `host=… port=… database=… user=…`.

    Memakai parsing yang sama dengan engine (termasuk override `?host=`/`?port=`). Bila URL tak
    terbaca atau ambigu (`@` mentah di password), tidak satu pun bagian URL ditampilkan.
    """
    if url.count("@") > 1:
        return _UNKNOWN_TARGET
    try:
        parsed = make_url(to_async_url(url))
        dialect = asyncpg_dialect()  # type: ignore[no-untyped-call]
        _, args = dialect.create_connect_args(parsed)  # type: ignore[no-untyped-call]
    except Exception:  # pesan parser bisa memuat potongan URL: jangan diteruskan
        return _UNKNOWN_TARGET

    def show(value: Any, default: object = "?") -> str:
        if isinstance(value, list | tuple):
            return ",".join(show(v, default) for v in value)
        return str(value or default)

    fields = (
        f"host={show(args.get('host'))} port={show(args.get('port'), _DEFAULT_PORT)} "
        f"database={show(args.get('database'))} user={show(args.get('user'))}"
    )
    return _UNKNOWN_TARGET if "@" in fields else fields
