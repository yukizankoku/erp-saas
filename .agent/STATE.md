# STATE — status terkini proyek

> Diperbarui setiap checkpoint oleh PM Agent. Maks. 150 baris; ganti isi lama, jangan menumpuk riwayat.

**Diperbarui:** 2026-12-05 10:35 WIB (run 2026-12-05T1007, Sabtu — kuota tak terbaca, mode normal)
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

- #12 P1-11 Lampiran record (PR #69, merged 4 Des): tabel `attachments` (RLS, migrasi `0007` down_revision `0004`;
  `0005`/`0006` disambung setelahnya), signed PUT ke `<id>.upload` → magic bytes → kunci final; unduh
  selalu attachment+nosniff; kuota tenant; registry akses induk deny-by-default (`require_permission` → #71).
  ADR 0009. Security PASS-WITH-NITS putaran 2. Follow-up → #71 (integrasi RBAC + GC objek yatim, stat/HEAD, kuota restore).

- Run OVERRIDE 4 Des (siang, perintah PO): konflik #63/#64 dengan develop diselesaikan lewat merge (tanpa force-push);
  rantai migrasi linear `0004 → 0007 → 0005 → 0006`; #64 ditumpuk di atas #63; larangan eskalasi diterapkan di #64;
  akar CI merah #63 diperbaiki (lihat Catatan teknis). Issue #71 dibuat.
- Review security merge `9c77b71` + guard eskalasi `e4b6fb7` (run 4 Des malam, Tier B): PASS-WITH-NITS, tanpa
  bypass; temuan low/nit → #72 (termasuk pertanyaan PO: batasi pemberian role sesuai scope aktor, rekomendasi Opsi A).
- #5 P1-04 MFA TOTP (PR #63) dan #6 P1-05 RBAC bagian A (PR #64): **merged PO 4 Des** (merge commit `106ff2d`, `648f68e`).
  #5 & #6 ditutup; bagian B → #65. `FIELD_ENCRYPTION_KEYS` sudah diset PO di Vercel.
- **Neon produksi dimigrasi 4 Des** (run `db-migrate` 47271882135, disetujui PO): `0003` → `0004 → 0007 → 0005 → 0006`
  (head), `alembic check` bersih, `app_runtime` diprovisioning ulang & login terverifikasi (direct+pooled). Cadangan:
  branch Neon `pre-migrate-20261204-0610-648f68e` (kedaluwarsa 11 Des).

- #9 P1-08 audit trail **bagian A** (PR #77, merged 5 Des `806fc91`): `audit_log` partisi bulanan 2026-12..2028-12
  + DEFAULT, RLS FORCE di induk & tiap partisi, `app_runtime` hanya SELECT/INSERT induk (tanpa hak di partisi),
  pencatatan otomatis `after_flush` (diff field), redaksi field sensitif (`__audit_redact__`), `logout` diaudit,
  `AuditService` + `core.audit.view`. Migrasi `0009`. ADR 0010, runbook `audit-partitions.md`. Security PASS-WITH-NITS
  (2 putaran). #9 tetap terbuka untuk bagian B (API HTTP, login per tenant, retensi, metrik gagal audit logout).
- #15 P1-14 penomoran dokumen (PR #78, merged 5 Des `69c2eb9`): `number_series` + `number_series_counters` (RLS,
  migrasi `0010`), pola `{COMPANY}{BRANCH}{YYYY}{YY}{MM}{DD}{SEQ:n}`, reset per zona waktu branch/company, counter
  `FOR UPDATE` dalam transaksi pemanggil (rollback tak menghabiskan nomor), kunci seri (TOCTOU), kode org divalidasi,
  nomor ≤ 64 char. ADR 0011. Security PASS-WITH-NITS (2 putaran). Belum ada route HTTP. #15 ditutup.
- #8 P1-07 registry modul **bagian A** (PR #79, merged 5 Des `933965e`): `ModuleManifest` + `manifest.py` per modul,
  validasi startup (dependensi/siklus/permission menu), `tenant_modules` (migrasi `0011`, company hanya menonaktifkan,
  closure dependensi), `menu_for`, `require_module` (404 fail-closed; tanpa company → disable company mana pun = 404),
  `set_enabled` wajib `core.modules.configure` + DataScope (fail-closed). ADR 0012. Security PASS-WITH-NITS (2 putaran).
  #8 tetap terbuka untuk bagian B (endpoint menu/konfigurasi, `menu_for` strict, paket → modul).

- #7 P1-06 harness isolasi (PR #81, merged 5 Des `0c4bbf5`): setiap (METHOD, path) wajib `IsolationSpec` atau
  pengecualian berjustifikasi (`backend/tests/isolation/specs.py`); runner 401/403/kontrol 2xx/404 lintas tenant, serangan
  pada seed terpisah. Rute bisnis baru WAJIB menambah spec. Helper `principal_headers` disesuaikan saat PR #74 merged.

## Dalam review / menunggu
- **PR #80** (#11 Recycle Bin, `needs-po`): `__recyclable__` opt-in (org Company/Branch/Warehouse), izin per entitas,
  migrasi `0012` (down `0011`, CHECK audit + aksi `purge`), ADR 0013. Security PASS-WITH-NITS (2 putaran), `test` hijau.
  **Terblokir:** `smoke` gagal — Neon `branches limit exceeded` (10/10; usang: `preview/feat/59-…`, `preview/agent/lock`).
  Setelah PO membebaskan branch → re-run `smoke` → merge. Belum ada route HTTP.
- #73 selesai: PR #75 **merged** 5 Des (bucket throttle `mfa-pw` untuk semua re-auth password MFA, activate 1 jatah,
  meta-test rute: set rute tanpa principal app-wide = allowlist persis — rute publik baru wajib ditambah ke allowlist).
  Nit diterima: 429 vs 403 saat `mfa-fail` terkunci. PR #74 sudah di-merge develop (576 test hijau).
- **PR #74** (#3 bagian B1, `needs-po`): tenant di access token — login `tenant_id`, `POST /auth/switch-tenant`, refresh &
  aktivasi MFA bawa `tid` (cek ulang keanggotaan; menutup #72 item 1), `GET /auth/tenants` via policy RLS
  `self_membership_select` + GUC `app.self_user_id` (addendum ADR 0008 §4). Migrasi `0008` (down `0006`). Port
  `TenantAccessPort` (auth tidak impor iam). Security PASS-WITH-NITS→PASS (2 putaran). Develop (#77) sudah di-merge ke
  branch ini; rantai `0006 → 0008 → 0009 → 0010 → 0011` (develop di-merge lagi, 719 test lokal hijau). Setelah merge: migrasi Neon 0006→head.

## Berikutnya (urutan)
1. Tindak lanjut PR #74 (keputusan PO; CI hijau).
2. **#3 bagian B2** (API CRUD company/branch/warehouse + `X-Company-Id` di list + `CompanySettingsPatch`; ditumpuk di
   atas PR #74), lalu bagian B #9 (API audit) & #8 (endpoint menu/konfigurasi modul) — semua butuh PR #74.
   Tanpa #74: kandidat #11 P1-10 soft delete/Recycle Bin (dependensi P1-08 bagian A sudah ada), #14, #16.
3. #65 P1-05b (undangan, profil, API role/scope). Catatan: `create_membership(role_ids=...)` belum memakai guard
   eskalasi — undangan dengan role wajib memanggil `_guard_within_actor`; nit terbuka: non-Owner bisa menangguhkan /
   mengubah scope Owner yang bukan Owner terakhir (tanyakan PO). P1-05 membuka #7/#8/#9/#14.
4. #71 lampiran → `require_permission` (setelah #3B). Follow-up auth (buat issue): peringatan login perangkat
   baru, pemangkasan `auth_throttles`.
5. #18 P1-17 i18n/zona waktu/mata uang (menunggu #3) → #19 P1-18 design system.
Migrasi Neon berikutnya: push `origin/develop` ke `ops/db-migrate` (fast-forward) → PO approve.

## Keputusan PO (4 Des 2026, chat)
- "KERJAKAN SEKARANG": selesaikan konflik #63/#64 (selesai di run 2026-12-04T1134).
- #64: **larangan eskalasi — ya** (aktor non-Owner hanya memberi permission yang ia pegang).
- `FIELD_ENCRYPTION_KEYS` sudah diset di Vercel.
- Email production (Resend, #59 setup, penjadwal outbox): **HOLD** — jangan diminta/diingatkan sampai PO membuka lagi.
- Migrasi Neon produksi `0003 → 0006`: dijalankan & disetujui PO (selesai).
- Ruleset `main` diaktifkan PO (enforcement active). Rule `required_status_checks` masih tanpa check (opsional: `security`).
- Repo sengaja **public**: Vercel Hobby memblokir deploy repo private bila author commit bukan pemilik akun (commit
  agent = "Claude"). Menyimpang dari Keputusan #7 PRD (Private) → ditinjau ulang bersama Keputusan #4 (Vercel Pro /
  VPS) sebelum trial publik; PRD diubah lewat PR hanya bila PO memutuskan.

## Keputusan PO (1 Des 2026, chat)
- #50 NPWP company: **Opsi B** — NPWP badan tanpa enkripsi level field (data publik), disamarkan di UI; enkripsi
  tetap wajib untuk NIK/NPWP orang (HR/payroll). #50 ditutup.
- Tenant/company aktif (#3 B): **tenant dikunci di access token** (dipilih saat login / endpoint ganti tenant → token
  baru, cek keanggotaan); **company aktif lewat header `X-Company-Id`** divalidasi ke hak akses user tiap request.
- Penyedia email production: **Resend** → #59.
- Routine tanpa `get_session`/`list_events`: Sab–Min normal, Sen–Jum **mode hemat** (PLAYBOOK A1.4).
- #34 & #24 ditutup (selesai). `db-production` Required reviewers aktif (terbukti run `db-migrate` menunggu approve).

## Menunggu PO
- PR #80: kuota branch Neon penuh (opsi A/B/C di komentar PR; rekomendasi A: hapus branch preview usang).
- Tidak ada lainnya yang mendesak. Opsional: isi check wajib di ruleset `main` (mis. `security`).
- HOLD (jangan diingatkan): Resend — domain, `RESEND_API_KEY`, `MAIL_FROM`, `MAILER_BACKEND=resend`,
  `OUTBOX_DISPATCH_SECRET`; penjadwal outbox (secret/variabel Actions setelah #68 sampai `main`).

## Catatan teknis
- Hemat kuota: kerjakan tugas di sesi dengan riwayat pendek (runner); sesi panjang yang bangun setelah jeda
  membaca ulang seluruh konteks (±2% kuota mingguan per bangun).
- Sub-agent berbagi folder kerja dengan PM → PM memakai `git worktree` untuk kerja paralel; stage file eksplisit.
- Sesi agent cloud tidak bisa TCP ke Postgres Neon (hanya HTTPS); uji Neon lewat GitHub Actions (`neon-smoke`).
  Migrasi produksi: push commit ke `ops/db-migrate` → PO approve environment `db-production` (runbook neon.md).
  Token agent tidak bisa approve deployment (403 "Resource not accessible by integration") — harus PO di UI.
- PostgreSQL uji lokal: `PG_DEV_DIR=/var/tmp/erp-pg eval "$(scripts/dev_pg.sh)"` — jangan di bawah `/tmp/claude-0`
  (izinnya berkala kembali ke 700 → server crash).
- GitHub **tidak menjalankan workflow `pull_request` bila PR konflik** (`mergeable_state: dirty`) → selesaikan konflik
  (merge develop ke branch), bukan close/reopen.
- CI `backend`: uji migrasi naik/turun memakai DB bersih `erp_migrate` (data test berisi user ber-MFA membuat
  downgrade `0005` menolak, sesuai ADR 0007). Uji lokal juga di DB bersih.
- TypeScript dikunci 6.x; proxy menolak hapus branch (lock via commit fast-forward, ADR 0002); runner persisten (ADR 0003).

## Operasi agent (30 Nov 2026)
- Run memakai **routine UI sesi baru** (lihat `.agent/ROUTINES.md`): "ERP · Work run malam" (00:07 & 18:07),
  "ERP · Work run siang akhir pekan" (Sab–Min 05:07/10:07/15:07), "ERP · Laporan harian" (04:47). Uji laporan OK (#54).
- Sesi routine hanya mendapat sebagian tool `claude-code-remote` (tanpa `get_session`/`list_events`) → kuota mingguan
  tak terbaca; ikuti fallback PLAYBOOK A1.4 (run 1 Des 00:07 NO-GO karena ini, sebelum fallback ada).
