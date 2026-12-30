"""Konfigurasi aplikasi dari environment variable (12-factor).

Nama & logo aplikasi sengaja dapat diganti tanpa mengubah kode (PRD: nama aplikasi belum final).

Urutan sumber (belakangan menang): `<repo>/.env`, `<repo>/.env.local` (dari `neon env pull`),
`backend/.env`, lalu environment variable proses.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_REPO_DIR = _BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(_REPO_DIR / ".env", _REPO_DIR / ".env.local", _BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "[APP_NAME]"
    app_short_name: str = "[APP_NAME]"
    app_logo_url: str | None = None
    environment: Literal["local", "test", "preview", "staging", "production"] = "local"

    # Neon: aplikasi memakai koneksi pooled (DATABASE_URL, host "-pooler");
    # migrasi memakai koneksi direct (DATABASE_URL_UNPOOLED dari `neon env pull`).
    # APP_DATABASE_URL (role `app_runtime`, tanpa BYPASSRLS) diutamakan di atas DATABASE_URL, yaitu
    # variabel integrasi Neon/Vercel yang memakai role owner dan tidak bisa diubah. Migrasi tidak
    # membaca keduanya dari sini (lihat app/core/migration_target.py).
    database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("APP_DATABASE_URL", "DATABASE_URL"),
    )
    database_url_direct: str | None = Field(
        default=None,
        validation_alias=AliasChoices("DATABASE_URL_DIRECT", "DATABASE_URL_UNPOOLED"),
    )
    # 0 = tanpa pool di aplikasi (NullPool) — disarankan untuk serverless (Vercel) karena
    # pooling sudah dilakukan PgBouncer Neon. >0 = ukuran pool untuk server berumur panjang (VPS).
    database_pool_size: int = 5

    api_prefix: str = "/api/v1"
    log_format: Literal["json", "text"] = "json"  # env LOG_FORMAT (PRD §10.6)

    # Ports & adapters (ADR 0005). Nilai tak dikenal ditolak saat provider dibangun.
    storage_backend: str = "local"  # local | memory
    mailer_backend: str = "console"  # console | memory | resend (staging/production: hanya resend)
    jobqueue_backend: str = "memory"  # memory | postgres
    realtime_backend: str = "memory"  # memory
    job_lease_seconds: int = 900  # job `running` lebih lama dari ini dapat diambil ulang
    storage_local_root: str = ".data/storage"
    # Rahasia penanda-tangan URL lokal. Kosong = acak per proses (URL tak valid setelah restart).
    storage_signing_secret: str | None = None

    # Lampiran (CORE-ATT, ADR 0009). Kuota tenant dari paket (`attachment_bytes`, ADR 0020).
    attachment_max_bytes: int = Field(default=25 * 1024 * 1024, ge=1)
    attachment_upload_url_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    attachment_download_url_ttl_seconds: int = Field(default=60, ge=10, le=900)
    # Upload pending lebih tua dari ini: tak dihitung kuota, tak bisa dikonfirmasi. Pendek agar
    # tiket yang ditinggalkan tak lama mengunci penggunanya; wajib >= umur URL unggah + 60 (#229).
    attachment_pending_ttl_seconds: int = Field(default=900, ge=60, le=86400)
    # Batas byte `pending` per pengguna per tenant = kelipatan `attachment_max_bytes` (#213).
    attachment_pending_max_files_per_user: int = Field(default=2, ge=1, le=100)
    # Batas jumlah baris `pending` per pengguna (berkas mungil tak tertahan batas byte).
    attachment_pending_max_count_per_user: int = Field(default=100, ge=1, le=10_000)
    # Tiket unggah per pengguna per tenant dalam 60 detik terakhir, apa pun akhirnya (#229).
    attachment_uploads_per_minute_per_user: int = Field(default=60, ge=1, le=10_000)

    # Recycle Bin (CORE-REC-05, ADR 0013): lama data terhapus disimpan sebelum di-purge job.
    recycle_retention_days: int = Field(default=30, ge=1, le=3650)

    # Email produksi (Resend, HTTP API) + outbox global (CORE-IAM-02, #59). Secret tak pernah dilog.
    resend_api_key: SecretStr | None = None
    mail_from: str | None = None  # mis. "App <no-reply@domain-terverifikasi>"
    # Secret endpoint `POST /api/internal/email-outbox/dispatch`. Kosong = endpoint mati (404).
    outbox_dispatch_secret: SecretStr | None = None
    outbox_batch_size: int = Field(default=20, ge=1, le=100)
    outbox_max_attempts: int = Field(default=6, ge=1, le=20)
    outbox_recipient_retention_days: int = Field(
        default=30, ge=1, le=365
    )  # lalu penerima disamarkan
    outbox_lease_seconds: int = Field(default=300, ge=30, le=3600)

    # Autentikasi (ADR 0006). Rahasia HS256 access token: wajib ≥ 32 karakter di staging/production;
    # kosong di lokal/test = acak per proses (token tak valid setelah restart).
    auth_token_secret: str | None = None
    auth_access_token_ttl_seconds: int = Field(default=900, ge=60, le=900)  # PRD §10.2: ≤ 15 menit
    # Umur refresh token (idle): diperpanjang di setiap rotasi, tak melewati umur sesi.
    auth_refresh_token_ttl_days: int = Field(default=14, ge=1, le=30)
    auth_session_max_days: int = Field(default=30, ge=1, le=90)  # umur absolut satu sesi login
    auth_password_reset_ttl_minutes: int = Field(default=30, ge=5, le=60)
    # Pendaftaran mandiri (ADR 0022): tertutup kecuali PO memerintahkan membukanya.
    signup_enabled: bool = False
    # Email pendaftaran per hari untuk seluruh server. Siapa saja bisa memicunya, jadi sisakan kuota
    # pengirim email untuk reset kata sandi dan undangan (docs/runbooks/limits.md).
    signup_emails_per_day: int = Field(default=40, ge=1)
    # Email undangan per hari dari semua tenant Trial bersama-sama: satu orang bisa membuat beberapa
    # tenant Trial. Jumlah keempat batas di bagian ini harus menyisakan kuota
    # harian pengirim email (100) untuk email reset kata sandi.
    trial_invite_emails_per_day: int = Field(default=20, ge=1)
    # Email notifikasi per hari dari semua tenant Trial bersama-sama; ikut dijumlahkan di atas.
    trial_notification_emails_per_day: int = Field(default=10, ge=1)
    # Email reset kata sandi per hari ke semua alamat yang belum terbukti; ikut dijumlahkan juga.
    unproven_reset_emails_per_day: int = Field(default=10, ge=1)
    # MFA TOTP (ADR 0007). Kunci enkripsi field `kid1:base64(32 byte),kid0:...` (pertama = aktif).
    # Wajib valid di staging/production (gagal tertutup); kosong di lokal/test = kunci dev publik.
    field_encryption_keys: SecretStr | None = None
    # Header IP klien yang ditulis ulang oleh proxy tepercaya (mis. `x-real-ip` di Vercel).
    # Kosong = alamat koneksi langsung. Jangan isi dengan header yang bisa dikirim klien apa adanya.
    client_ip_header: str | None = None
    # URL aplikasi web untuk tautan di email (reset password).
    web_base_url: str = "http://localhost:5173"

    @model_validator(mode="after")
    def _pending_outlives_upload_url(self) -> Self:
        # Lebih pendek = kuota sudah bebas padahal URL unggahnya masih bisa dipakai. Margin: baris
        # dibuat (awal transaksi) lebih dulu dari URL-nya.
        if self.attachment_pending_ttl_seconds < self.attachment_upload_url_ttl_seconds + 60:
            raise ValueError(
                "attachment_pending_ttl_seconds must be >= attachment_upload_url_ttl_seconds + 60"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
