# STATE — status terkini proyek
> Diperbarui setiap checkpoint oleh PM Agent. Maks. 150 baris; ganti isi lama, jangan menumpuk riwayat.

**Diperbarui:** 2026-12-19 02:05 WIB (run 2026-12-19T0011, Sabtu — kuota tak terbaca, mode normal akhir pekan; PR #122, #123, #124 merged)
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
- #71 P1-11b (PR #116, merged 17 Des `02b9d8f`): lampiran pakai `require_permission` (`core.attachments.view`/`create`)
  + izin induk (`org.company.view`/`edit`, DataScope); jalur attachment_id 404 seragam; router di `app/modules/attachments/`;
  `FAIL_CLOSED_PLACEHOLDERS` kosong; ADR 0009 addendum. Sisa follow-up #69: `stat`/HEAD storage, kuota saat restore (belum ada issue).
- #87 (PR #89) GC lampiran — `enqueue_gc_for_active_tenants` **belum dipanggil penjadwal**; #88 (PR #90) prune `auth_throttles` via dispatch outbox.
- #21 B1 (PR #106, merged 9 Des `40b49a8`): saved view (`SavedViewStore` localStorage), group by, lookup referensi. Sisa #21: panel nyata, metadata backend, Recycle Bin UI.
- #17 B web (PR #108, merged 10 Des `d73621f`): lonceng top bar (polling 60 dtk, stop pada 404/403 → aman sebelum #104),
  `/notifications` & `/notifications/preferences`, `safeLink`. Sisa: klien bertipe setelah #104, tautan menu setelah #100.
- #18 B2 (PR #103, merged 8 Des): bahasa & zona waktu user di web (localStorage). Status "Vercel" selalu `pending` — abaikan saat merge.

- **Merged PO 14 Des** (Neon dibebaskan, PR #113 prune preview usang sebelum smoke/db-migrate): PR #74 (tenant di token,
  migrasi `0008`), #80 (Recycle Bin, migrasi `0012`), #97 (API org + `X-Company-Id`), #100 (API menu/konfigurasi modul),
  #96 (pemilih tenant web). Head migrasi develop = `0012`. **Neon produksi belum dimigrasi ke head** (push `ops/db-migrate` → PO approve).
- #18 B1 (PR #101, merged 14 Des `8fdfe7a`): master `currencies` + `exchange_rates` (RLS FORCE), FK
  `companies.functional_currency`, migrasi `0014` (down `0012`) → **head develop = `0014`**. ADR 0016. Ikut: klien OpenAPI
  diregenerasi (develop basi pasca #100) & `test_isolation` kini bergantung `mod_tables` (akar "flaky" grant `tenant_modules`).
  Nit: `set_rate` company ≠ X-Company-Id aktif → 409. Sisa #18: route kurs, business_date di transaksi.
- #17 A backend (PR #104, merged 15 Des `da7b906`): notifikasi/preferensi/jam tenang (RLS FORCE, runtime S/I/U),
  `notify()` + email via outbox, API `/api/v1/notifications` (8 IsolationSpec, mode harness `self`), ADR 0017. Migrasi
  `0015` disambung ke `0014` → **head develop = `0015`**. Bagian B (web klien bertipe) terbuka di #17.
- #18 route kurs (PR #118, merged 17 Des `349c2f9`): `/api/v1/currency/{currencies,rates,rates/lookup}` + `PUT /rates`
  (upsert, `configure`); rate/amount string desimal (angka JSON → 422); company ≠ `X-Company-Id` → 422; 4 IsolationSpec.
  Sisa #18: filter list kurs, business_date di transaksi, preferensi bahasa user di server.
- #18 filter kurs (PR #119, merged 18 Des `481b167`): `GET /currency/rates` + `from`/`to`/`currency`/`rate_type`/`company_id`/`level`/`date_from`/
  `date_to`, urut `rate_date` desc. company di luar scope → 403, ≠ `X-Company-Id` → 422. QA PASS-WITH-NITS (nit test ditambah).
  Sisa #18 (kembali `status:ready`): business_date di transaksi, preferensi bahasa user di server.

- #8 B web (PR #121, merged 18 Des `a944681`): shell memakai `GET /modules/menu`. Nit: ikon manifest belum di `icons.tsx`.
- #65 profil + #18 bahasa server (PR #122, merged 19 Des `5670b18`): `PATCH /api/v1/auth/me` (full_name NFC tanpa Cc/Cf/Zl/Zp,
  locale id|en, timezone IANA via dep `tzdata`; null = reset), migrasi `0016` (users.locale/timezone) → **head develop = `0016`**,
  security_event `profile_updated`, web sinkron (antrean PATCH). Security PWN 2 putaran. #65 sisa: undangan, aktif/nonaktif, foto, API role/scope.
- #16 approval bagian A (PR #123, merged 19 Des `8c63689`): ADR 0018, migrasi `0017` (6 tabel RLS FORCE, `approval_actions`
  append-only, `approval_requests` UPDATE per kolom), modul `approval/` tanpa HTTP, hook `__approval__` + `approval_status` milik
  engine (409 `record.approval_pending`). Default fail-closed: tak ada route cocok → 422 `approval.no_route` (auto-approve hanya bila
  tak ada flow), self-approval dilarang + empat mata, jabatan/atasan → 422. **Head develop = `0017`**. Sisa #16: bagian B (HTTP, email, HR).
- #21 Recycle Bin (PR #124, merged 19 Des `1d12dd6`): `GET /recycle-bin`, `POST /{model}/{id}/restore`, `DELETE` purge, 3 IsolationSpec,
  halaman `/recycle-bin`. Batasan: purge meninggalkan lampiran/logo → #125 (wajib sebelum modul pertama memakai lampiran).

## Dalam review / menunggu
- **PR #94** (#13 bagian A, `needs-po`): library `backend/app/framework/imx/` — export CSV/XLSX ter-escape (formula
  injection, `allowed` wajib/`ALL_COLUMNS`), template XLSX (dropdown, contoh, Petunjuk), reader file tak tepercaya (zip bomb,
  defusedxml wajib, batas ukuran/baris/kolom/sel), validasi per baris (angka dibatasi anti-DoS), `run_import` dry-run/
  all-or-nothing/skip-errors, file error. Dep `openpyxl`, `defusedxml`. ADR 0015. Tanpa migrasi/route. Security FAIL→
  PASS-WITH-NITS (2 putaran). **Disambung ulang 19 Des** (`1a39c84`, dep + tzdata; 1079 test lokal; sebelumnya 16 Des `3412a11`, konflik errors.py: imx.* + entri develop digabung); lokal 947 test hijau; **CI hijau semua termasuk `smoke`** — blokir Neon teratasi. Bagian B (route, job,
  lampiran, dynamic fields, IsolationSpec) tetap di #13.
- **PR #82** (#14 dynamic fields, `needs-po`): `custom_field_definitions` (RLS FORCE, tanpa DELETE), override company,
  nilai kanonik JSONB, 422 per field, visibilitas per role, GIN `jsonb_path_ops` (tanpa LEAKPROOF, ADR 0014 §6).
  **Disambung ulang 19 Des** (`26b4fc9`): migrasi `0013` down `0017` → bila merged **head = `0013`**. Lokal 1056 test hijau;
  CI hijau (termasuk `smoke`). Security PASS-WITH-NITS (2 putaran). Merge menunggu PO (label `needs-po`).
- **PR #98** (#9 bagian B1, `needs-po`, **ditumpuk di atas #74**): API audit read-only `GET /api/v1/audit/records/{type}/{id}`
  & `/audit/events` (filter, kursor), `core.audit.view`, batas company fail-closed di service (`visible_company_ids`),
  validasi tanggal 1970–9000/entity_type/action → 422, 2 IsolationSpec, ADR 0010 addendum B. Tanpa migrasi. Security
  PWN 2 putaran (semua temuan diperbaiki). `InvalidInput` ditambah di errors.py (= versi #97 → konflik kecil saat merge).
  **Disambung ulang 19 Des** (`ad5c09f`, konflik main.py/specs.py; fixture att/currency); lokal 932 test hijau, CI hijau. Sisa #9: login per tenant, retensi per paket, metrik gagal audit logout,
  saring entity_type per izin modul.

## Berikutnya (urutan)
1. PR `needs-po` #82, #94, #98 sinkron develop & CI hijau — tunggu PO. Merge salah satu → sambung ulang yang lain.
2. #16 bagian B (API approval + IsolationSpec); #65 sisa (undangan — wajib `_guard_within_actor`; aktif/nonaktif; Owner hanya oleh Owner).
3. Frontend: ikon manifest `icons.tsx`, halaman nyata rute menu (org, iam, kurs, modul, penomoran, audit). #125 sebelum lampiran dipakai.
4. #18 sisa `business_date` di transaksi; #72 sisa; #26 signup; #22/#23 generator.
Migrasi Neon berikutnya: push `origin/develop` ke `ops/db-migrate` (fast-forward) → PO approve.

## Keputusan PO (4 Des 2026, chat)
- #64: **larangan eskalasi — ya** (aktor non-Owner hanya memberi permission yang ia pegang).
- Email production (Resend, #59 setup, penjadwal outbox): **HOLD** — jangan diminta/diingatkan sampai PO membuka lagi.
- Migrasi Neon produksi `0003 → 0006`: dijalankan & disetujui PO (selesai).
- Repo sengaja **public** (Vercel Hobby; menyimpang dari Keputusan #7 PRD) → ditinjau ulang bersama Keputusan #4 sebelum trial publik.

## Keputusan PO (1 Des 2026, chat)
- #50 NPWP company: **Opsi B** — NPWP badan tanpa enkripsi level field (data publik), disamarkan di UI; enkripsi
  tetap wajib untuk NIK/NPWP orang (HR/payroll). #50 ditutup.
- Tenant/company aktif (#3 B): **tenant dikunci di access token** (dipilih saat login / endpoint ganti tenant → token
  baru, cek keanggotaan); **company aktif lewat header `X-Company-Id`** divalidasi ke hak akses user tiap request.
- Penyedia email production: **Resend** → #59. `db-production` Required reviewers aktif.

## Menunggu PO
- PR #82: disambung ulang ke head `0015`, CI hijau semua — siap diputuskan PO (merge). PR #98: disambung ulang 16 Des, CI hijau. PR #94: disambung ulang 16 Des, CI hijau (smoke ok).
- Migrasi Neon produksi `0006 → head` setelah PR migrasi merged (push `ops/db-migrate`, PO approve).
- HOLD (jangan diingatkan): Resend (domain, secret, `MAILER_BACKEND`, `OUTBOX_DISPATCH_SECRET`) & penjadwal outbox.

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
- Backlog: #65/#71/#72/#26 tak lagi terblokir #74 (merged 14 Des).
- Operasi agent: routine UI sesi baru (lihat `.agent/ROUTINES.md`): work run 00:07 & 18:07, Sab–Min 05:07/10:07/15:07, laporan 04:47.
