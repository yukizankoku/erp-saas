# STATE — status terkini proyek
> Diperbarui setiap checkpoint oleh PM Agent. Maks. 150 baris; ganti isi lama, jangan menumpuk riwayat.

**Diperbarui:** 2026-12-19 10:35 WIB (run 2026-12-19T1011, Sabtu — kuota tak terbaca, mode normal; merge #127 diblokir auto mode lagi; PR #130, #131 dibuka)
**Fase aktif:** 1 — Platform Inti · **Mode:** active
**Batas pemakaian:** berhenti bila mingguan ≥ 65% Sen–Jum; Sab–Min WIB s.d. 100% (keputusan PO 25 Nov). Terakhir: mingguan 6% (30 Nov 20:42 WIB).

## Selesai
- Fase 0 lengkap; P1 selesai/merged s.d. 5 Des: #2 fondasi data (ADR 0004), #36/#37/#47 tenant ORM & FK komposit, #3 A
  (migrasi 0001 org), #10 ports+jobs (ADR 0005), #4 auth (ADR 0006), #59 outbox email, #12 lampiran (ADR 0009), #5 MFA,
  #6 RBAC A, #9 audit A (ADR 0010, partisi bulanan), #15 penomoran (ADR 0011), #8 registry modul A (ADR 0012),
  #7 harness isolasi (rute bisnis baru WAJIB IsolationSpec), #72 (3)(5), #18 A, #19 design system. Detail: git log/ADR.
- **Neon produksi dimigrasi 4 Des** ke `0006` (runbook neon.md); cadangan pre-migrate kedaluwarsa.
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
- **PR #130** (#8 nit, CI hijau, siap merge): path SVG 10 ikon manifest di `web/src/shell/icons.tsx` + `hasIcon()` + test.
- **PR #131** (#18, siap merge bila CI hijau): halaman `/settings/exchange-rates` (tabel+filter, upsert PUT, kurs string,
  422 per field, 403). Batasan: form selalu tampil (belum ada izin per user di web), belum ada `X-Company-Id`/filter company.
- **PR #127** (#16 B1, siap merge — **squash-merge agent diblokir auto mode routine**): API `/api/v1/approval` (flows/versions/
  routes/levels/publish = `configure`; inbox/requests/history/comment/cancel = `view`; approve/reject/return = `approve`,
  `expected_level` + `Idempotency-Key`). Scope company fail-closed di konfigurasi alur & request; id approver hanya untuk
  `configure`; submit tak diekspos. 15 IsolationSpec. Tanpa migrasi. Security PWN 2 putaran, CI hijau. Nit: scope.all buat
  alur company ≠ aktif; job harus pakai scope.all.
- **PR #128** (#65, `needs-po` — model keamanan): `POST /iam/members/{id}/suspend|reactivate` (`iam.member.edit`), Owner
  hanya diubah Owner, Owner aktif terakhir 409 `iam.last_owner` (juga `assign_roles`, dulu 403), non-Owner tak bisa ubah
  status/scope member berizin lebih. Tanpa migrasi. Security PWN 2 putaran, CI hijau. Nit: test guard di set_member_scopes, ORDER BY lock.
- **PR #129** (#125, siap merge bila CI hijau): purge menandai lampiran `rejected` + kosongkan metadata (filename/sha256),
  logo dijadwalkan GC hanya bila berprefiks `t/<tid>/logos/<company_id>/` & tak dirujuk; `logo_key` divalidasi prefiks
  (create dengan logo_key → 422). Fail-closed 422 `recycle.purge_attachments_unmapped`. `.gitleaksignore` (false positive).
  Security PWN 2 putaran. Follow-up: hapus baris rejected oleh maintenance, GC logo lama saat update.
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
1. PO merge #127/#129/#130/#131 (merge agent diblokir auto mode routine; sambung ulang bila konflik i18n) & putuskan #128, #82, #94, #98. Merge → sambung ulang yang lain.
2. #16 sisa (tautan email, form konfigurasi, HR, admin-cancel); #65 sisa (undangan — wajib `_guard_within_actor`; aktif/nonaktif; Owner hanya oleh Owner).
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
- Merge PR #127, #129, #130, #131 (squash-merge agent diblokir auto mode routine 19 Des, 2 run) — atau izinkan merge di routine.
- PR #128 (#65 suspend member + guard Owner): Opsi A merge (rekomendasi) / B ubah perilaku.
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
