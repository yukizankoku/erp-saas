# STATE — status terkini proyek

> Diperbarui setiap checkpoint oleh PM Agent. Maks. 150 baris; ganti isi lama, jangan menumpuk riwayat.

**Diperbarui:** 2026-12-04 00:35 WIB (run 2026-12-04T0009, mode hemat — kuota tak terbaca)
**Fase aktif:** 1 — Platform Inti · **Mode:** active
**Batas pemakaian:** berhenti bila mingguan ≥ 65% Sen–Jum; Sab–Min WIB s.d. 100% (keputusan PO 25 Nov). Terakhir: mingguan 6% (30 Nov 20:42 WIB).

## Selesai
- Fase 0 lengkap (PRD v0.3, monorepo, CI, agent ops, ADR 0001–0003, runner + jadwal).
- #2 P1-01 Fondasi data (PR #33): UUIDv7, konteks tenant per transaksi (aman savepoint), RLS FORCE fail-closed,
  BaseRecord + TenantRepository, 409 record.conflict, URL migrasi hanya dari env proses. ADR 0004. 115 test.
- #35 bentrok id → 409 (ikut PR #33).
- Neon: `neon init` + `neon deploy` OK; backend tersambung (PR #30) — `DATABASE_URL` pooled / `DATABASE_URL_UNPOOLED` direct.
- Vercel: preview deploy hijau (PR #32): web statis + FastAPI di `/api/*`, region sin1.
- Neon end-to-end terbukti lewat `neon-smoke` (PR #31): migrasi + /health/db ok.
- #34 role `app_runtime` dibuat di Neon produksi (PR #39) + `APP_DATABASE_URL` mengalahkan URL integrasi (PR #40).
- `neon-smoke` post-job cleanup diperbaiki (PR #43). #2 ditutup.
- #36 P1-01d filter tenant ORM (PR #44, keputusan PO Opsi B): kriteria tenant otomatis, identity map, deny-by-default
  tulis + CI `scripts/check_orm_banned_apis.py` (DML di CTE, `make_transient_to_detached`, `merge(load=False)`). Sisa → #47.
- #37 P1-01e FK komposit (PR #48): UNIQUE (tenant_id, id) otomatis, `tenant_fk()`, 23503 → 422 `record.reference_invalid`
  tanpa oracle, meta-test FK. ADR 0004 §4a/§7a.
- RLS produksi aktif: Vercel memakai `APP_DATABASE_URL` role `app_runtime` (PO, 28 Nov).
- #3 bagian A (PR #49): migrasi pertama `0001` — tenants (global, `app_runtime` SELECT saja), companies/branches/
  warehouses (BaseRecord + RLS, FK komposit, gudang–cabang satu company via FK 3 kolom), service + validasi.
  `infra/sql/app_runtime.sql` kini menjaga tenants read-only saat dijalankan ulang.
- #10 bagian B (PR #51): migrasi `0002` jobs (RLS, `app_runtime` tanpa DELETE), `PostgresJobQueue/Runner` (SKIP LOCKED,
  lease, handler dalam tenant_context, backoff, `last_error` teredaksi), channel realtime `t/<tenant>/…`. #10 ditutup.
- #47 sebagian (PR #52): redaksi kutip/telepon, larangan `session.query`, audit posisi FK, flush sebelum savepoint.
- #10 bagian A (PR #45): ports `ObjectStorage`/`Mailer`/`JobQueue`/`Realtime`/`PdfRenderer` + adapter dev/in-memory,
  pemilihan via env, key allowlist + kepemilikan tenant, signed URL kanonik; produksi menolak adapter dev saat dipakai. ADR 0005.
- #4 P1-03 Autentikasi (PR #55, merged PO 1 Des): Argon2id, JWT ≤15 mnt + cek sesi, refresh berotasi + deteksi reuse,
  lockout pesimis, rate limit `auth_throttles`, sesi/perangkat, reset password, `security_events`. ADR 0006. #4 ditutup.
- Neon produksi dimigrasi 1 Des (workflow `db-migrate`, disetujui PO): revisi kosong → `0003` (0001–0003 sekaligus),
  `alembic check` bersih, `app_runtime` diprovisioning ulang & login terverifikasi (direct+pooled). Cadangan:
  branch Neon `pre-migrate-20261201-0303-8d5f6b4` (kedaluwarsa 8 Des). Vercel: `AUTH_TOKEN_SECRET` &
  `CLIENT_IP_HEADER` sudah diset PO.

- #47 P1-01f celah lapis 1 ORM (PR #58, security PASS-WITH-NITS putaran 2): DML bersarang/CTE & Core `Table` DML
  ditolak, tanda tenant `(tenant_id, identity key)` untuk UPDATE/DELETE unit-of-work, INSERT ber-subquery BaseRecord
  ditolak, transaksi tanpa konteks tak bisa dipakai 2 tenant. Larangan CI tetap. Nit tersisa (komentar PR #58):
  `set_committed_value` pada PK, `from_statement` dengan `tenant_id` palsu — ditutup RLS. #47 ditutup.

- #59 P1-09c outbox email global + adapter Resend (PR #61, menggantikan #60): migrasi `0004` `email_outbox`
  (global, tanpa DELETE untuk `app_runtime`), dispatcher SKIP LOCKED + lease, endpoint
  `POST /api/internal/email-outbox/dispatch` (Bearer `OUTBOX_DISPATCH_SECRET`), token di-scrub, recipient
  disamarkan setelah 30 hari. Security PASS-WITH-NITS putaran 2. #59 ditutup.

- #67 P1-09d penjadwal email outbox (PR #68): workflow `email-outbox-dispatch.yml` (cron */5, nonaktif sampai variabel
  repo `OUTBOX_DISPATCH_ENABLED=true`) + runbook email. #67 ditutup.

## Menunggu CI / merge
- PR #69 [P1-11] Lampiran record (#12): tabel `attachments` (RLS, migrasi `0007` down_revision `0004` → **rebase setelah
  #63/#64**), unggah signed PUT ke `<id>.upload` → validasi magic bytes → kunci final; unduh selalu attachment+nosniff;
  kuota tenant; registry akses induk deny-by-default (TODO `require_permission` setelah #64). ADR 0009. Security
  putaran 1 (A) 1 MED+2 LOW diperbaiki, putaran 2 (B) ReDoS diperbaiki → PASS-WITH-NITS. Nit → buat issue follow-up
  (GC objek yatim/pending, stat/HEAD di port, kuota saat restore) setelah merge.

## Sedang ditinjau PO
- PR #63 [P1-04] MFA TOTP (#5) — `needs-po`: perubahan auth/enkripsi + secret baru `FIELD_ENCRYPTION_KEYS`
  (AES-256-GCM, dev key hanya local/test). Migrasi `0005`, ADR 0007, dep `cryptography`. Security putaran 1 (A)
  1 MED+5 LOW diperbaiki; putaran 2 (B) PASS-WITH-NITS (nit di badan PR → buat issue follow-up setelah merge).
  Request setup/activate kini wajib `password` (UI di #20).
- PR #64 [P1-05] RBAC bagian A (#6) — `needs-po` (model permission): ADR 0008, migrasi `0006` (down_revision `0004`,
  **rebase ke `0005` setelah #63 merged**), membership/role/permission/scope + `require_permission`, klaim `tid`,
  10 template role via `provision_tenant`, meta-test route. Security putaran 1 (A) 1 MED+4 LOW diperbaiki; putaran 2 (B)
  PASS-WITH-NITS. Pertanyaan PO: batasi `assign_roles` ke subset izin aktor? (rekomendasi: ya). Bagian B → #65.

## Berikutnya (urutan)
0. Setelah PR #63/#64 merged: rebase migrasi `0006` ke `0005`; lalu **#3 bagian B** (klaim `tid` saat login + ganti
   tenant; ADR 0008 sudah menetapkan `auth_sessions.active_tenant_id` & `POST /auth/switch-tenant`; terbuka: cara user
   melihat daftar tenant-nya saat login karena RLS) → #65 P1-05b. P1-05 membuka #7/#8/#9/#14.
1. #3 bagian B (API org): model tenant/company sudah diputuskan PO (lihat Keputusan PO). Prasyarat: tabel keanggotaan
   user–tenant (CORE-IAM-01) + perluasan auth (klaim tenant, endpoint ganti tenant) → ADR baru, `security` wajib.
2. Migrasi `0004` ke Neon + `db-provision-roles` (butuh approve PO). Penjadwal dispatch → PR #68.
3. Follow-up auth (buat issue): peringatan login perangkat baru, pemangkasan `auth_throttles`,
   undangan user.
4. #18 P1-17 i18n/zona waktu/mata uang (menunggu #3) → #19 P1-18 design system.

## Keputusan PO (1 Des 2026, chat)
- #50 NPWP company: **Opsi B** — NPWP badan tanpa enkripsi level field (data publik), disamarkan di UI; enkripsi
  tetap wajib untuk NIK/NPWP orang (HR/payroll). #50 ditutup.
- Tenant/company aktif (#3 B): **tenant dikunci di access token** (dipilih saat login / endpoint ganti tenant → token
  baru, cek keanggotaan); **company aktif lewat header `X-Company-Id`** divalidasi ke hak akses user tiap request.
- Penyedia email production: **Resend** → #59.
- Routine tanpa `get_session`/`list_events`: Sab–Min normal, Sen–Jum **mode hemat** (PLAYBOOK A1.4).
- #34 & #24 ditutup (selesai). `db-production` Required reviewers aktif (terbukti run `db-migrate` menunggu approve).

## Menunggu PO
- Edit prompt 2 routine kerja (paragraf LANGKAH 0 → teks di `.agent/ROUTINES.md`); agent tak bisa mengubah routine UI.
- #59: domain pengirim terverifikasi di Resend; set di Vercel `RESEND_API_KEY` (Sensitive), `MAIL_FROM`,
  `MAILER_BACKEND=resend`, dan **secret baru `OUTBOX_DISPATCH_SECRET`** (≥32 karakter acak; perlu persetujuan PO).
  Setujui run `db-migrate` untuk `0004`. Tanpa secret dispatch, staging/prod memberi warning `outbox`.
- PR #63 (MFA): tinjau & merge; set `FIELD_ENCRYPTION_KEYS` di Vercel (preview/staging/production) — secret baru.
- **CI Actions tidak terpicu** untuk commit terakhir PR #63 (7787895, perbaikan requirements.txt) dan PR #64 (a8dee0f):
  0 workflow run (cek 3 Des 18:30); hanya Vercel. Agent dilarang close/reopen/commit kosong → PO: close+reopen PR
  #63 & #64 (atau push commit) agar `backend`/`security`/`neon-smoke` berjalan sebelum merge.
- Aktifkan penjadwal outbox setelah #68 sampai `main`: secret Actions `OUTBOX_DISPATCH_SECRET`, variabel
  `OUTBOX_DISPATCH_URL`, `OUTBOX_DISPATCH_ENABLED=true` (docs/runbooks/email.md).
- Hapus branch `ccr-ff5000a3-rn225e` (proxy agent menolak hapus branch). Proteksi branch `main`.

## Catatan teknis
- Hemat kuota: kerjakan tugas di sesi dengan riwayat pendek (runner); sesi panjang yang bangun setelah jeda
  membaca ulang seluruh konteks (±2% kuota mingguan per bangun).
- Sub-agent berbagi folder kerja dengan PM → PM memakai `git worktree` untuk kerja paralel; stage file eksplisit.
- Sesi agent cloud tidak bisa TCP ke Postgres Neon (hanya HTTPS); uji Neon lewat GitHub Actions (`neon-smoke`).
  Migrasi produksi: push commit ke `ops/db-migrate` → PO approve environment `db-production` (runbook neon.md).
- `/tmp/claude-0` berkala kembali ke izin 700 → PostgreSQL uji lokal crash; jalankan `chmod 711 /tmp/claude-0` lalu
  `scripts/dev_pg.sh` lagi.
- TypeScript dikunci 6.x; proxy menolak hapus branch (lock via commit fast-forward, ADR 0002); runner persisten (ADR 0003).

## Operasi agent (30 Nov 2026)
- Run memakai **routine UI sesi baru** (lihat `.agent/ROUTINES.md`): "ERP · Work run malam" (00:07 & 18:07),
  "ERP · Work run siang akhir pekan" (Sab–Min 05:07/10:07/15:07), "ERP · Laporan harian" (04:47). Uji laporan OK (#54).
- Jadwal lama ke runner persisten dinonaktifkan; runner lama tidak dipakai lagi.
- Sesi routine hanya mendapat sebagian tool `claude-code-remote` (tanpa `get_session`/`list_events`) → kuota mingguan
  tak terbaca; ikuti fallback PLAYBOOK A1.4 (run 1 Des 00:07 NO-GO karena ini, sebelum fallback ada).
