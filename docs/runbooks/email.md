# Runbook — Email (Resend) & outbox

Arsitektur: aksi (reset password, password diubah) menulis baris ke tabel global `email_outbox` **dalam transaksi
yang sama**; pengirim terpisah mengirim lewat port `Mailer` (adapter `ResendMailer`, HTTP API Resend, tanpa SDK).
Endpoint auth tidak menunggu pengiriman (selalu 202 untuk reset). Batas paket: `docs/runbooks/limits.md`.

## Variabel lingkungan (Vercel: Preview + Production)

| Variabel | Isi | Catatan |
|---|---|---|
| `MAILER_BACKEND` | `resend` | Staging/production menolak backend lain (`console`/`memory`). |
| `RESEND_API_KEY` | API key Resend | **Secret** — tandai *Sensitive* di Vercel; jangan ditempel di chat/issue/log. |
| `MAIL_FROM` | mis. `App <no-reply@domain-anda>` | Domain harus terverifikasi di Resend (SPF/DKIM). |
| `OUTBOX_DISPATCH_SECRET` | acak >= 32 karakter | **Secret** — melindungi endpoint dispatch. Kosong/pendek = endpoint 404. |
| `OUTBOX_RECIPIENT_RETENTION_DAYS` | opsional (30) | Setelah N hari penerima baris selesai disamarkan. |
| `OUTBOX_BATCH_SIZE`, `OUTBOX_MAX_ATTEMPTS`, `OUTBOX_LEASE_SECONDS` | opsional (20 / 6 / 300) | |
| `SIGNUP_EMAILS_PER_DAY` | opsional (40) | Email pendaftaran per hari untuk seluruh server. Di bawah kuota harian penyedia (`limits.md`), supaya email lain tetap terkirim. |
| `TRIAL_INVITE_EMAILS_PER_DAY` | opsional (20) | Email undangan per hari dari semua tenant Trial bersama-sama. Jumlah empat baris ini harus menyisakan kuota harian penyedia untuk email reset. |
| `TRIAL_NOTIFICATION_EMAILS_PER_DAY` | opsional (10) | Email notifikasi per hari dari semua tenant Trial bersama-sama; selebihnya hanya tampil di aplikasi (ADR 0017 §6). |
| `UNPROVEN_RESET_EMAILS_PER_DAY` | opsional (10) | Email reset kata sandi per hari ke semua alamat yang belum terbukti (ADR 0022). |

Bangkitkan secret: `python -c "import secrets; print(secrets.token_urlsafe(48))"`.

## Langkah rilis
1. PO: verifikasi domain pengirim di Resend (DNS SPF/DKIM), buat API key, simpan sebagai env Sensitive di Vercel.
2. Jalankan migrasi `0004` (workflow `db-migrate`), lalu `db-provision-roles` agar hak `email_outbox` untuk `app_runtime`
   (SELECT/INSERT/UPDATE, tanpa DELETE) terpasang.
3. Deploy; atur penjadwal di bawah.

## Penjadwalan pengirim

Endpoint: `POST /api/internal/email-outbox/dispatch` dengan header `Authorization: Bearer <OUTBOX_DISPATCH_SECRET>`.
Respons: `{"claimed","sent","retried","dead","expired"}`. Aman dipanggil paralel/berulang (klaim `FOR UPDATE SKIP LOCKED`
+ lease; kunci idempotensi Resend = id baris). Frekuensi disarankan setiap 1-5 menit.

- **GitHub Actions** — workflow `.github/workflows/email-outbox-dispatch.yml` (issue #67), cron `*/5 * * * *`
  (minimum GitHub; repo publik → tanpa biaya menit) + `workflow_dispatch`. Mengaktifkan (PO, Settings → Secrets and variables → Actions):
  1. Secret repo `OUTBOX_DISPATCH_SECRET` = nilai yang **sama** dengan env Vercel `OUTBOX_DISPATCH_SECRET`.
  2. Variabel repo `OUTBOX_DISPATCH_URL` = `https://<host-produksi>/api/internal/email-outbox/dispatch`.
  3. Variabel repo `OUTBOX_DISPATCH_ENABLED` = `true` (selain itu job dilewati, tidak gagal).
  4. Uji sekali lewat "Run workflow"; harus `HTTP 200` + hitungan. Respons non-200 → job gagal → email notifikasi GitHub.
  `schedule` hanya berjalan dari default branch (`main`) dan bisa tertunda beberapa menit saat GitHub sibuk;
  GitHub menonaktifkan cron repo publik setelah 60 hari tanpa aktivitas repo. Mematikan: set `OUTBOX_DISPATCH_ENABLED` ≠ `true`.
- **Vercel Cron** memanggil lewat HTTP GET dan mengirim `Authorization: Bearer $CRON_SECRET`; endpoint ini hanya POST,
  jadi Vercel Cron memerlukan perantara/penyesuaian terpisah (paket Hobby juga membatasi cron ke 1x/hari). Belum dipakai.

## Retry, kedaluwarsa, dan token
- Gagal sementara (timeout, 429, 5xx): retry dengan backoff 1, 2, 4, ... menit (maks 1 jam), sampai `OUTBOX_MAX_ATTEMPTS`.
- Gagal permanen (4xx selain 408/409/429), template rusak, batas percobaan, atau lewat `expires_at` -> `dead`.
- `email_outbox.params` memuat token reset hanya sementara; ditimpa `{}` saat `sent`/`dead`. `last_error` diredaksi
  (tanpa token/alamat). Masa simpan penerima: baris `sent`/`dead` lebih tua dari `OUTBOX_RECIPIENT_RETENTION_DAYS`
  (default 30) disamarkan menjadi `a***@domain` oleh pengirim. Baris lama dipangkas role owner (aplikasi tidak punya DELETE).
- Pemecahan masalah: `SELECT status, attempts, last_error, next_attempt_at FROM email_outbox ORDER BY created_at DESC LIMIT 20;`
