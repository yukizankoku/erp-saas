# STATE — status terkini proyek
> Diperbarui setiap checkpoint oleh PM Agent. Maks. 150 baris; ganti isi lama, jangan menumpuk riwayat.

**Diperbarui:** 2026-12-11 00:40 WIB (run 2026-12-11T0011, Jumat — kuota tak terbaca, mode hemat)
**Fase aktif:** 1 — Platform Inti · **Mode:** active
**Batas pemakaian:** berhenti bila mingguan ≥ 65% Sen–Jum; Sab–Min WIB s.d. 100% (keputusan PO 25 Nov). Terakhir: mingguan 6% (30 Nov 20:42 WIB).

## Selesai
- Fase 0 lengkap (PRD v0.3, monorepo, CI, agent ops, ADR 0001–0003). #2 P1-01 fondasi data (PR #33, ADR 0004): UUIDv7, tenant per transaksi, RLS FORCE fail-closed, BaseRecord, 409 conflict.
- Neon (PR #30/#31, `neon-smoke`), Vercel preview (PR #32), `app_runtime` produksi (#34, PR #39/#40).
- #36 P1-01d filter tenant ORM (PR #44, keputusan PO Opsi B): kriteria tenant otomatis, identity map, deny-by-default
  tulis + CI `scripts/check_orm_banned_apis.py` (DML di CTE, `make_transient_to_detached`, `merge(load=False)`). Sisa → #47.
- #37 P1-01e FK komposit (PR #48): UNIQUE (tenant_id, id) otomatis, `tenant_fk()`, 23503 → 422 `record.reference_invalid`
  tanpa oracle, meta-test FK. ADR 0004 §4a/§7a.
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
- #47 P1-01f celah lapis 1 ORM (PR #58): DML bersarang/CTE & Core DML ditolak, tanda tenant unit-of-work. Nit tersisa (komentar PR #58) ditutup RLS. #47 ditutup.
- #59 P1-09c outbox email global + adapter Resend (PR #61): `email_outbox` (migrasi `0004`), dispatcher SKIP LOCKED, endpoint `POST /api/internal/email-outbox/dispatch`. #59 ditutup.
- #12 P1-11 Lampiran record (PR #69, merged 4 Des): tabel `attachments` (RLS, migrasi `0007` down_revision `0004`;
  `0005`/`0006` disambung setelahnya), signed PUT ke `<id>.upload` → magic bytes → kunci final; unduh
  selalu attachment+nosniff; kuota tenant; registry akses induk deny-by-default (`require_permission` → #71).
  ADR 0009. Security PASS-WITH-NITS putaran 2. Follow-up → #71 (integrasi RBAC + GC objek yatim, stat/HEAD, kuota restore).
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
- #72 item (3)+(5) (PR #83, merged 5 Des `08f0f19`): guard eskalasi mengunci FOR SHARE membership, membership_role,
  role aktor; target dikunci FOR UPDATE lebih dulu; 40P01/55P03 → 409 `record.version_conflict` (handler global);
  meta-test `SETUP_PRINCIPAL_ALLOWLIST` (5 route). ADR 0008 addendum. Security PASS-WITH-NITS (2 putaran). Sisa #72: (1)→#74, (2)(6)→#71, (4) PO+#65.
- #18 P1-17 bagian A (PR #84, merged 5 Des `f5f1a91`): `@erp/i18n`, `core/money.py`, `core/business_date.py`, `check_i18n_keys.py`. Bagian B terbuka.
- #19 P1-18 design system & app shell (PR #85, merged 5 Des `2ca3673`): `packages/ui` (`@erp/ui`), app shell `web/`, router
  lazy per modul, katalog `/_catalog`, `docs/design/`. Menu statis `STATIC_MENU` (diganti API #100). #19 ditutup.
- #87 (PR #89) GC lampiran — `enqueue_gc_for_active_tenants` **belum dipanggil penjadwal**; #88 (PR #90) prune `auth_throttles` via dispatch outbox.
- #21 B1 (PR #106, merged 9 Des `40b49a8`): saved view (`SavedViewStore` localStorage), group by, lookup referensi. Sisa #21: panel nyata, metadata backend, Recycle Bin UI.
- #17 B web (PR #108, merged 10 Des `d73621f`): lonceng top bar (polling 60 dtk, stop pada 404/403 → aman sebelum #104),
  `/notifications` & `/notifications/preferences`, `safeLink`. Sisa: klien bertipe setelah #104, tautan menu setelah #100.
- #18 B2 (PR #103, merged 8 Des): bahasa & zona waktu user di web (localStorage). Status "Vercel" selalu `pending` — abaikan saat merge.

## Dalam review / menunggu
- **PR #94** (#13 bagian A, `needs-po`): library `backend/app/framework/imx/` — export CSV/XLSX ter-escape (formula
  injection, `allowed` wajib/`ALL_COLUMNS`), template XLSX (dropdown, contoh, Petunjuk), reader file tak tepercaya (zip bomb,
  defusedxml wajib, batas ukuran/baris/kolom/sel), validasi per baris (angka dibatasi anti-DoS), `run_import` dry-run/
  all-or-nothing/skip-errors, file error. Dep `openpyxl`, `defusedxml`. ADR 0015. Tanpa migrasi/route. Security FAIL→
  PASS-WITH-NITS (2 putaran). `test` hijau; **terblokir:** `pyproject.toml` memicu `smoke` → Neon branch limit. Bagian B (route, job,
  lampiran, dynamic fields, IsolationSpec) tetap di #13.
- **PR #80** (#11 Recycle Bin, `needs-po`): `__recyclable__` opt-in (org Company/Branch/Warehouse), izin per entitas,
  migrasi `0012` (down `0011`, CHECK audit + aksi `purge`), ADR 0013. Security PASS-WITH-NITS (2 putaran), `test` hijau.
  **Terblokir:** `smoke` gagal — Neon `branches limit exceeded` (10/10; usang: `preview/feat/59-…`, `preview/agent/lock`).
  Setelah PO membebaskan branch → re-run `smoke` → merge. Belum ada route HTTP.
- **PR #82** (#14 dynamic fields, `needs-po` karena blocker sama): `custom_field_definitions` (RLS FORCE, tanpa DELETE),
  override company, nilai kanonik JSONB, 422 per field, visibilitas per role, GIN `jsonb_path_ops` (tak dipakai di bawah
  RLS — LEAKPROOF sengaja TIDAK dipasang, ADR 0014 §6). Migrasi `0013` down `0011` → sambung ulang ke `0012` setelah
  PR #80 merged. Security PASS-WITH-NITS (2 putaran), `test` hijau, `smoke` gagal (Neon branch limit).
- **PR #96** (#20 sisa, `needs-po`, **ditumpuk di atas #74**): pemilih tenant (login/MFA/top bar, switch-tenant, remount
  shell `tenantEpoch`, deteksi `tid` berubah saat refresh + sinkron antar-tab tanpa token). Security PWN 2 putaran. `smoke` gagal (Neon).
- **PR #97** (#3 B2, `needs-po`, **ditumpuk di atas #74**): API `/api/v1/org` company/cabang/gudang (tanpa delete/migrasi),
  `If-Match` 428/409, tulis company wajib `full_companies`, batas settings (≤5 level/50 kunci/16KB gabungan), 13 IsolationSpec,
  harness `reference_invalid`/`own_tenant`. Security FAIL→PWN (2 putaran). Nit `_require_full_company` (ctx/scope None) diperbaiki fail-closed (commit `9f750dd`, 10 Des;
  795 test lokal hijau); sudah di-merge ke PR #100 (`cc58cb6`, 11 Des, 807 test lokal hijau).
  Urutan merge: #74 → #96/#97 (diff ke develop memuat #74 sampai #74 merged).
- **PR #74** (#3 bagian B1, `needs-po`): tenant di access token (login `tenant_id`, `POST /auth/switch-tenant`, refresh & MFA
  bawa `tid`, `GET /auth/tenants` via RLS `self_membership_select`). Migrasi `0008` (down `0006`), rantai `0006→0008→…→0011`.
  Security PASS. `smoke` gagal (Neon). Setelah merge: migrasi Neon 0006→head. Menutup #72 item 1.
- **PR #98** (#9 bagian B1, `needs-po`, **ditumpuk di atas #74**): API audit read-only `GET /api/v1/audit/records/{type}/{id}`
  & `/audit/events` (filter, kursor), `core.audit.view`, batas company fail-closed di service (`visible_company_ids`),
  validasi tanggal 1970–9000/entity_type/action → 422, 2 IsolationSpec, ADR 0010 addendum B. Tanpa migrasi. Security
  PWN 2 putaran (semua temuan diperbaiki). `InvalidInput` ditambah di errors.py (= versi #97 → konflik kecil saat merge).
  Sisa #9: login per tenant, retensi per paket, metrik gagal audit logout, saring entity_type per izin modul.
- **PR #100** (#8 bagian B, `needs-po`, **ditumpuk di atas #97 → #74**): `GET /modules/menu` (`require_member` + marker
  `MEMBER`, strict fail-closed ∩ izin view, bentuk `MenuNode`), `GET /modules` (`core.modules.view`), `PUT /modules/{code}/enabled`
  (tenant wajib `scope.all`; company wajib ada & di `full_companies`, 403 identik; cocok `X-Company-Id` via `match_active_company`
  bersama org). Tanpa migrasi. ADR 0012 addendum B. Security FAIL→PWN (2 putaran). 806 test lokal hijau. Urutan merge: #74 → #97 → #100.
  Nit: cek company sebelum advisory lock; test positif `full_companies` toggle company. "Paket → modul" ditunda (belum ada model paket).
- **PR #101** (#18 bagian B1, tanpa gerbang PO): master `currencies` (global, 22 kode ISO, `app_runtime` SELECT), `exchange_rates`
  (RLS FORCE, kurs transaksi/pajak terpisah, company opsional, repo menyaring per scope company fail-closed), FK
  `companies.functional_currency` (+ pre-flight), service `set_rate/list_rates/get_rate/convert`. Migrasi `0014` down `0011`
  (sambung ulang bila #74/#80/#82 merged lebih dulu). ADR 0016. Security FAIL→PWN (2 putaran). 758 test lokal hijau.
  Merge bila CI hijau — `smoke` terblokir Neon 10/10. Nit: `set_rate` company ≠ X-Company-Id aktif → 409, bukan update.
- **PR #104** (#17 bagian A backend, tanpa gerbang PO): `notifications`/`notification_preferences`/`notification_settings`
  (migrasi `0015` down `0011`, RLS FORCE, runtime S/I/U), `notify()` + job email via outbox, jam tenang menunda email,
  API `/api/v1/notifications` (8 IsolationSpec, harness mode `self`), izin `core.notifications.view/edit`. ADR 0017. Security
  PWN 2 putaran. 782 test lokal hijau. `smoke` terblokir Neon. Isolasi per user via repo+meta-test (RLS per user = opsi PO).
  Test `test_audit_migration` mengunci head `0015` → sesuaikan saat sambung ulang rantai migrasi. Bagian B (web) terbuka.

## Berikutnya (urutan)
1. Tindak lanjut PR #74 → #96/#97 (keputusan PO; semua terblokir `smoke`/Neon 10/10).
2. Frontend: ganti `STATIC_MENU` dengan `GET /modules/menu` (setelah #100). Tanpa #74: #18 bagian B, #17 B (web notifikasi) — keduanya butuh migrasi → `smoke` terblokir selama kuota branch Neon penuh
3. #65 P1-05b (undangan, profil, API role/scope). Catatan: `create_membership(role_ids=...)` belum memakai guard
   eskalasi — undangan dengan role wajib memanggil `_guard_within_actor`; nit terbuka: non-Owner bisa menangguhkan /
   mengubah scope Owner yang bukan Owner terakhir (tanyakan PO). P1-05 membuka #7/#8/#9/#14.
4. #71 lampiran → `require_permission` (setelah #3B; GC/stat sudah via #87). Follow-up auth (buat issue): peringatan login perangkat baru. Penjadwal GC lampiran (worker/cron per tenant) — kemungkinan butuh secret/variabel baru → gerbang PO.
5. #18 sisa B (preferensi bahasa user, business_date di transaksi, zona waktu web, route kurs setelah #97); #20 sisa pemilih tenant (setelah #74); #21 P1-20 halaman list/form dari metadata (cek dependensi #14/PR #82).
Migrasi Neon berikutnya: push `origin/develop` ke `ops/db-migrate` (fast-forward) → PO approve.

## Keputusan PO (4 Des 2026, chat)
- #64: **larangan eskalasi — ya** (aktor non-Owner hanya memberi permission yang ia pegang).
- Email production (Resend, #59 setup, penjadwal outbox): **HOLD** — jangan diminta/diingatkan sampai PO membuka lagi.
- Migrasi Neon produksi `0003 → 0006`: dijalankan & disetujui PO (selesai).
- Repo sengaja **public**: Vercel Hobby memblokir deploy repo private bila author commit bukan pemilik akun (commit
  agent = "Claude"). Menyimpang dari Keputusan #7 PRD (Private) → ditinjau ulang bersama Keputusan #4 (Vercel Pro /
  VPS) sebelum trial publik; PRD diubah lewat PR hanya bila PO memutuskan.

## Keputusan PO (1 Des 2026, chat)
- #50 NPWP company: **Opsi B** — NPWP badan tanpa enkripsi level field (data publik), disamarkan di UI; enkripsi
  tetap wajib untuk NIK/NPWP orang (HR/payroll). #50 ditutup.
- Tenant/company aktif (#3 B): **tenant dikunci di access token** (dipilih saat login / endpoint ganti tenant → token
  baru, cek keanggotaan); **company aktif lewat header `X-Company-Id`** divalidasi ke hak akses user tiap request.
- Penyedia email production: **Resend** → #59. `db-production` Required reviewers aktif.

## Menunggu PO
- PR #74, #80, #82, #94, #96, #97, #98, #100, #101, #104: kuota branch Neon penuh (10/10, dicek ulang 11 Des 00:15 via API Neon — masih penuh; usang: `preview/feat/59-resend-mailer-outbox`, `preview/agent/lock`, `pre-migrate-…648f68e` kedaluwarsa 11 Des) (opsi A/B/C di komentar PR; rekomendasi A: hapus branch preview usang).
- HOLD (jangan diingatkan): Resend — domain, `RESEND_API_KEY`, `MAIL_FROM`, `MAILER_BACKEND=resend`,
  `OUTBOX_DISPATCH_SECRET`; penjadwal outbox (secret/variabel Actions setelah #68 sampai `main`).

## Catatan teknis
- Sesi agent cloud tidak bisa TCP ke Postgres Neon (hanya HTTPS); uji Neon lewat GitHub Actions (`neon-smoke`).
  Migrasi produksi: push commit ke `ops/db-migrate` → PO approve environment `db-production` (runbook neon.md).
  Token agent tidak bisa approve deployment (403) — harus PO di UI.
- PostgreSQL uji lokal: `PG_DEV_DIR=/var/tmp/erp-pg eval "$(scripts/dev_pg.sh)"` — jangan di bawah `/tmp/claude-0`
  (izinnya berkala kembali ke 700 → server crash).
- GitHub **tidak menjalankan workflow `pull_request` bila PR konflik** (`mergeable_state: dirty`) → selesaikan konflik
  (merge develop ke branch), bukan close/reopen.
- CI `backend`: uji migrasi naik/turun memakai DB bersih `erp_migrate` (data test berisi user ber-MFA membuat
  downgrade `0005` menolak, sesuai ADR 0007). Uji lokal juga di DB bersih.
- Flaky lokal (11 Des): `test_production_route_isolation[/api/v1/modules…]` sesekali `permission denied for table tenant_modules`
  di run penuh; lolos saat diulang. Pantau di CI; bila berulang → selidiki urutan test migrasi modul vs grant role uji.
- Backlog `status:ready` habis-terblokir: #65/#71/#72/#26 butuh #74; #21/#22/#23 butuh #80/#82; #18 sisa butuh migrasi/#97; #25 butuh PO (storage).
- Operasi agent: routine UI sesi baru (lihat `.agent/ROUTINES.md`): work run 00:07 & 18:07, Sab–Min 05:07/10:07/15:07, laporan 04:47.
