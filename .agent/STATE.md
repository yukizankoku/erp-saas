# STATE — status terkini proyek
> Diperbarui setiap checkpoint oleh PM Agent. Maks. 150 baris; ganti isi lama, jangan menumpuk riwayat.

**Diperbarui:** 2026-12-27 WIB (run 2026-12-27T0011; s.d. PR #205 merged; PR #208/#209/#211 menunggu merge PO)
**Fase aktif:** 1 — Platform Inti · **Mode:** active
**Batas pemakaian:** berhenti bila mingguan ≥ 65% Sen–Jum; Sab–Min WIB s.d. 100% (keputusan PO 25 Nov). Terakhir: mingguan 6% (30 Nov 20:42 WIB).

## Selesai
- Fase 0 lengkap; P1 selesai/merged s.d. 5 Des: #2 fondasi data (ADR 0004), #36/#37/#47 tenant ORM & FK komposit, #3 A
  (migrasi 0001 org), #10 ports+jobs (ADR 0005), #4 auth (ADR 0006), #59 outbox email, #12 lampiran (ADR 0009), #5 MFA,
  #6 RBAC A, #9 audit A (ADR 0010, partisi bulanan), #15 penomoran (ADR 0011), #8 registry modul A (ADR 0012),
  #7 harness isolasi (rute bisnis baru WAJIB IsolationSpec), #72 (3)(5), #18 A, #19 design system. Detail: git log/ADR.
- #71 lampiran via `require_permission` (PR #116); #87 GC lampiran; #88 prune throttles; #21 B1 saved view (PR #106);
  #17 B web notifikasi (PR #108); #18 B2 bahasa web (PR #103). Sisa #69: `stat`/HEAD storage. Status "Vercel" `pending` — abaikan.
- **Merged PO 14 Des** (Neon dibebaskan, PR #113 prune preview usang sebelum smoke/db-migrate): PR #74 (tenant di token,
  migrasi `0008`), #80 (Recycle Bin, migrasi `0012`), #97 (API org + `X-Company-Id`), #100 (API menu/konfigurasi modul),
  #96 (pemilih tenant web). Head migrasi develop = `0012`. Neon produksi kini `0021` = head (26 Des).
- #18 kurs & mata uang (PR #101/#118/#119, ADR 0016, migrasi `0014`), #17 A notifikasi (PR #104, ADR 0017, migrasi `0015`),
  #8 B menu web (PR #121). Detail: git log/ADR.
- #65 profil + #18 bahasa server (PR #122, merged 19 Des `5670b18`): `PATCH /api/v1/auth/me` (full_name NFC tanpa Cc/Cf/Zl/Zp,
  locale id|en, timezone IANA via dep `tzdata`; null = reset), migrasi `0016` (users.locale/timezone) → **head develop = `0016`**,
  security_event `profile_updated`, web sinkron (antrean PATCH). Security PWN 2 putaran. #65 sisa: undangan, aktif/nonaktif, foto, API role/scope.
- #16 approval bagian A (PR #123, merged 19 Des `8c63689`): ADR 0018, migrasi `0017` (6 tabel RLS FORCE, `approval_actions`
  append-only, `approval_requests` UPDATE per kolom), modul `approval/` tanpa HTTP, hook `__approval__` + `approval_status` milik
  engine (409 `record.approval_pending`). Default fail-closed: tak ada route cocok → 422 `approval.no_route` (auto-approve hanya bila
  tak ada flow), self-approval dilarang + empat mata, jabatan/atasan → 422. **Head develop = `0017`**. Sisa #16: bagian B (HTTP, email, HR).
- #21 Recycle Bin (PR #124, merged 19 Des `1d12dd6`): `GET /recycle-bin`, `POST /{model}/{id}/restore`, `DELETE` purge, 3 IsolationSpec,
  halaman `/recycle-bin`. Batasan: purge meninggalkan lampiran/logo → #125 (wajib sebelum modul pertama memakai lampiran).
- **Merged 19 Des:** #127/#132/#133/#135 approval API, inbox, form alur, nama pengaju (#16; nit: kondisi route JSON mentah, level draf belum bisa
  diedit/hapus), #129 purge lampiran/logo, #130 ikon manifest, #131 halaman kurs, #134 `business_date_for` (**#18 ditutup**).
- **Merged 20 Des (run 0011):** #136 (`4f6e85a`) halaman `/settings/modules` (#8; toggle tenant/company, core terkunci, konfirmasi).
  #137 (`9f906cf`) `submitted_by_name` di detail request + `actor_name` di aksi/`/history` + filter `document_type` inbox, web `/approvals`
  (#16; nit: test campuran jenis, empty-state filter). #138 (`8797a58`) pemilih company nyata (`GET /org/companies`, simpan per tenant,
  `X-Company-Id` global hanya origin sendiri, bukan auth/daftar company) (#3; nit: fetch ganda saat company pertama, pemilih cabang belum ada).
- **20 Des (run 0511+):** #140/#141/#143 halaman & pencarian company/cabang/gudang (#3; NPWP terisi tak bisa dikosongkan lewat UI;
  urutan tanpa company_id = (code, id)). #142 ADR 0019 metadata list/form (UI-META-1..5). #144 select jenis dokumen inbox. Detail: git log.
- **Run 0011 (21 Des):** #146 (`41052ce`, #145 ditutup) UI-META-1: `framework/ui_meta.py` (`ModelUI`/`FieldUI`, registry,
  `build_meta`, meta-test), `__ui__` org.company/branch/warehouse, kunci i18n `model.org.*`. QA PWN (nit: `_has_tenant_index`
  terima kolom di posisi mana pun → uji EXPLAIN di #147; cek `endpoints.base`). Tanpa migrasi/route.
- **21 Des:** #149 (`52b15a0`, #147) UI-META-3 `framework/list_query.py` (filter/sort/total/groups), dipakai list org. Nit: `in` berkoma, `filter[cf.*]`.
- **Run 1811 (22 Des):** #153 (`1258956`, #9 B) audit `login` per tenant di `audit_log` tenant tujuan (login ber-tenant, MFA verify,
  switch-tenant; `details.via`), transaksi sama → fail-closed; `from_tenant_id` hanya di security_events; ditolak → tanpa audit.
  `_log_switched` → `_record_tenant_entry`. ADR 0010 addendum C. Security PWN (nit diperbaiki). Lokal 1106 test hijau. Tanpa migrasi.
  Sisa #9 (kembali `status:ready`): retensi per paket; API audit di PR #98.
- **23 Des:** #155 (#154) log JSON §10.6 (`request_id`/`tenant_id`, redaksi); sisa: Sentry (DSN, PO). #158 (#157) GC logo lama saat diganti
  (ADR 0013 addendum); `logo_key` terjadwal GC tak bisa dipasang lagi. Detail: git log/ADR.
- **Run 0011 (24 Des):** #159 (`2682b8b`, #3) logo company: presign PUT/GET (png/jpeg/webp ≤1 MiB), PATCH verifikasi objek
  (ukuran/tipe/magic bytes) → 422 `org.logo_*`; UI logo di form company. Sec & QA PWN. Unggahan yatim belum di-GC.
- **Run 1811 (24 Des):** #162 (`79688ec`, #161 ditutup) route dev `PUT/GET /_local-storage/{key}` (HMAC saja, tenant dari `t/<uuid>`,
  403 seragam `storage.url_invalid`, 413 `storage.body_too_large` streaming, GET nosniff + CSP sandbox + no-store), **hanya
  ENVIRONMENT local/test** + backend local/memory; proxy Vite dev. Unggah logo kini end-to-end lokal. ADR 0009 addendum. Sec PWN 2 putaran.
  Nit: belum ada test kunci-direktori → 404, test HTTP lampiran. Unggahan yatim belum di-GC.
- **Run 0011 (25 Des):** PR #163 (`f878e70`, merged; #3) hapus (soft delete) `DELETE /api/v1/org/{companies,branches,warehouses}/{id}` (If-Match,
  204, `org.*.delete`; anak aktif → 409 `org.in_use` dicek TANPA filter company aktif/scope; tak terlihat 404 → scope 403 → anak),
  `Repository.soft_delete` kini `check_write_scope` (tanpa DataScope = tak dibatasi), 3 IsolationSpec, web `DeleteDialog` bersama.
  QA r1 FAIL → diperbaiki, r2 PASS-WITH-NITS → diperbaiki. Sisa #3: UI `settings` company, pemilih cabang aktif.
- **Run 0011 (26 Des):** #168 (`e1a70fe`, #167 ditutup) ADR 0020 tugas 1: `tenant_plans` (global, SELECT-only runtime), migrasi
  `0018` → **head develop = `0018`**, `platform_start_trial` (SECURITY DEFINER; hanya tenant = konteks `app.tenant_id` & status
  active), katalog `app/core/plans/catalog.py` (Starter/Business angka sementara, TBD PO), `EntitlementService` fail-closed,
  cache dibuang akhir transaksi. Backfill tenant lama → business/active. QA PWN, Sec PWN 2 putaran. Belum ada penegakan.
  Catatan: signup #26 wajib bind konteks dulu; cache tak dibuang saat ROLLBACK TO SAVEPOINT; tenant baru via provisioning
  belum dapat baris (fail-closed saat penegakan aktif → tugas 6/7/11).
- **Run 0011 (26 Des):** #170 (`69d5691`, #169 ditutup) ADR 0020 tugas 2: `PlanLimitExceeded` 409 / `PlanReadOnly` 403 (+`details`
  di Problem Details), `core.plan.view` (Owner/Admin template), `GET /api/v1/tenant/plan` (batas + pemakaian via count publik
  iam/org/attachments). QA & Sec PWN. Nit → #171. Admin tenant lama belum punya `core.plan.view` (backfill → PO).
- **Run 0511 (26 Des):** #174 (`6a53bee`, #173 ditutup) halaman `/settings/plan` + menu (ADR 0020 tugas 10A; banner shell menunggu tugas 6).
  #175 (`bd41b44`, #171 sisa 1 butir: guard GUC 42501 → gabung migrasi signup #26) cache entitlement dibuang saat rollback savepoint.
  #177 (`8bf4d8f`, #176 ditutup) `scripts/plan.py` show/assign/override (kredensial owner, dry-run default, audit `plan_change` satu transaksi;
  runbook tenant-plan.md; belum dijalankan ke produksi), `to_async_url`/`describe_target` parse URL seperti SQLAlchemy. Sec PWN 2 putaran.
- **Run 1011 (26 Des):** #181 (`1990c3b`, #179) nama aksesibel tombol pencarian TopBar + tabel paket muat di 390px.
  #182 (`009f998`, #178) API `/api/v1/numbering/series` (GET/POST/PATCH If-Match) & `POST /numbering/preview` (tanpa tulis);
  `NumberSeries` kini ber-`__scope_columns__` company+cabang (seri company butuh scope company penuh; `next_number` sengaja tanpa
  scope seri); helper `app/framework/http_version.py`. Sec & QA PWN. #184 (`8690175`, #180) halaman `/settings/numbering`; izin tulis web
  diuji lewat preview (403 = hanya-baca). QA PASS terhadap backend nyata. Tanpa migrasi. Tindak lanjut: #183.
- **Run 1511 (26 Des):** #188 (`be2ead9`, #186) editor kondisi route approval (`web/src/approval/condition.ts`; tak terwakili = mode JSON
  utuh; nominal "50.000" ditolak); nit → #190 (termasuk 500 pada nilai ber-NUL). #187 (`c5c1b6a`, #185) `POST /auth/sessions/revoke-others`
  + tombol web; urutan kunci user → sesi. Sec PWN; celah bawaan tingkat sedang → #189 (p1).
  #191 (`db15f9b`, #183) seri unik per scope hanya bila aktif, migrasi `0019` → **head develop = `0019`**, 409 `pattern_reused`/`series_busy`.
- **Sesi PO 26 Des (run 2026-12-26T1559, manual):** semua butir "Menunggu PO" diputuskan & dijalankan. Merged ke develop:
  #151 (`e535fab`, #150 ditutup; fingerprint gitleaks), #82 (`06ea2da`, #14 ditutup; migrasi `0013` kini down `0019`),
  #94 (`6c0bb8f`, #13 bagian A; sisa bagian B), #98 (`ec4944e`, #9 B1), #128 (`3993d8e`, #65 suspend/aktifkan + guard Owner),
  #193 (`1c8ce20`, ADR 0020 Keputusan PO 8–10: trial default di `provision_tenant`, angka paket final, migrasi `0020`
  sinkron role Admin ke template + `security_events`; offline `--sql` melewati sinkronisasi) → **head develop = `0020`**
  (`0019 → 0013 → 0020`). #195 (#72 butir 4 ditutup): batas scope aktor saat memberi akses (assign/scope/aktifkan ulang/
  tambah izin role/undangan). Security 2 putaran (FAIL → PWN). Issue baru: #192 (UI-META-2 sambung field kustom), #194 (p1).
  Neon produksi `0012 → 0020` sukses (run 51932135871). PR #196 (`7f0c5f5`): trial 30 hari (migrasi `0021`) → **head develop = produksi = `0021`**.
- **Run 2026-12-26T1755 (manual, PO "lanjutkan"):** #198 (`fbaae3c`, #194 ditutup) non-Owner hanya mengubah role/scope/status member
  yang seluruh scope-nya ⊆ scope aktor; ubah izin role butuh semua pemegang ⊆ scope; guard sebelum no-op; aktor tanpa membership ditolak.
  Sec PWN (temuan 3 bawaan → #201). #199 (`179c700`, #189 ditutup) re-auth MFA cek ulang sesi pemanggil di bawah kunci user
  (401 + `mfa.reauth_aborted`), tantangan MFA sebelum `password_changed_at` ditolak, halaman Sesi tanpa galat palsu. Sec PWN, temuan
  diperbaiki. #200 (`dd6e94f`, #190 butir 1–3): NUL di teks/kondisi approval → 422, `between` terbalik ditolak backend & editor, peringatan
  nominal "1.500" di mode JSON. Sisa #190: tipe campuran `in`, pemilih cabang/company. Tanpa migrasi.
- **Run 2026-12-26T1852 (manual, PO "lanjutkan"):** #203 (`3e11cd8`, #201 ditutup) semua penulis IAM (termasuk `create_role`/`update_role`)
  ambil advisory lock `iam_authz:<tenant>` PERTAMA; `lock_timeout` 3s bila kosong; tolak isolasi > READ COMMITTED; `_lock_target`
  `populate_existing`. Sec 2 putaran PWN. #204 (`e4ff3d9`, #190 ditutup) pemilih company/cabang by nama + daftar nominal campuran.
  #205 (`295fa49`, #192 ditutup) meta memuat field kustom nyata (adapter `meta/custom_fields.py`, `require_member` kini isi `role_ids`/
  `grants_all`, ETag = digest field terlihat; `file` dilewati). Sec PWN. Tanpa migrasi.
## Dalam review / menunggu
- **Run 2026-12-27T0011 — PR terbuka, CI hijau, QA lulus, merge diblokir auto mode (squash-merge agent ditolak) → PO merge:**
  #208 (#207 ADR 0020 tugas 8A) API audit memfilter `occurred_at >= now - audit_retention_days` (port `Entitlements`; `visible_since`
  wajib di `AuditService.search/history`; fail-closed → kosong; `date_from` lama dipotong). QA PWN (nit: kontrol positif fail-closed, uji tepi 89/91 hr).
  #209 (#171) `count_active_members` hitung `active`+`invited` (`SEAT_STATUSES`), assert override tersimpan di IsolationSpec; butir lain sudah ada.
  #211 (#210 ADR 0020 tugas 4) allowlist modul paket di `resolve_enabled`/`set_enabled` (409 `plan.limit_exceeded` key=modules); semua modul
  kini core → runtime tak berubah. QA PWN, nit uji `require_module` diperbaiki (`212ba5a`, CI belum dicek). Tanpa migrasi.
- **#165 ADR 0020 Diterima** (PO 25 Des): Trial 30 hr (PO 26 Des, migrasi `0021`; awalnya 14)/5 user/1 co/2 cab/2 gdg/200 MB; tenant lama `business`; audit lihat 90 hr,
  simpan fisik min 1 thn; baca-saja +profil/password/MFA/paket; arsip 30 hr→purge manual; user suspend tak dihitung.
  Tugas 1, 2, 7 (CLI saja; job `plans.lifecycle` belum), 10A selesai; tenant dari provisioning kini Trial (#193). 3–6, 8, 9, 10B, 11
  belum ada issue. Job partisi audit (8) tak mendesak (partisi s.d. 2028-12; butuh jalur owner). Nit #171 masih terbuka.
## Berikutnya (urutan)
1. ADR 0020 tugas 3, 5, 6, 8B (job `audit.prune_partitions`, jalur owner) (penegakan paket; provisioning kini Trial). Penulis IAM baru (undangan, hapus role,
   batas kursi) WAJIB `_serialize_authz_changes` pertama (ADR 0008).
2. #16 sisa (tautan email, HR, admin-cancel); #65 sisa (undangan — `create_membership(actor_id=...)` sudah ber-guard; foto, API role/scope).
3. Adapter storage nyata (S3-kompatibel; biaya/layanan → PO); route local-storage dev selesai (#162). Frontend: halaman nyata rute menu (iam — perlu API HTTP dulu, audit: API #98 sudah merged); UI `settings` company. Pemilih cabang
   butuh desain konteks cabang di backend (belum ada `X-Branch-Id`) — perlu architect dulu.
4. #21: UI-META-4/5 (list/form generik web; `FieldMeta` web belum punya `custom`/`label`/`multiple`/`filterOps` dari meta;
   label field kustom wajib dirender sebagai teks — ADR 0019);
   #26 signup; #22/#23 generator (#14 kini merged).
## Keputusan PO (26 Des 2026, chat)
- Merge PR #82, #94, #98, #128 (perilaku Owner/last-owner/anti-eskalasi disetujui) & #151 (fingerprint `.gitleaksignore`).
- #72 (4): scope target saat memberi role/scope ⊆ scope aktor (Opsi A). Perubahan member di luar scope aktor juga dibatasi → #194.
- Tenant baru dari provisioning: Trial 14 hari; pilot buatan platform → Business lewat `scripts/plan.py`.
- Role Admin template tenant lama disamakan ke template (tambah saja, tanpa purge; risiko izin yang sengaja dicabut kembali diterima).
- Angka Starter (10 user/1 co/5 cab/5 gdg/2 GB/audit 180 hr/import 5.000) & Business (50/5/20/20/10 GB/365 hr/10.000) disetujui.
- Trial 30 hari (bukan 14): katalog + migrasi `0021` (`platform_start_trial` diganti, baris trial lama tidak diperpanjang).
- Migrasi Neon produksi ke head: disetujui PO; `0012 → 0020` (run 51932135871) & `0020 → 0021` (run 51937002970) sukses 26 Des.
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
- HOLD (jangan diingatkan): Resend (domain, secret, `MAILER_BACKEND`, `OUTBOX_DISPATCH_SECRET`) & penjadwal outbox.
## Catatan teknis
- Uji backend akhir di database **baru** dengan `CI=true`: grant sisa di DB lokal menutupi fixture grant yang kurang (CI #182 sempat gagal).
- Sesi agent cloud tidak bisa TCP ke Postgres Neon (hanya HTTPS); uji Neon lewat GitHub Actions (`neon-smoke`).
  Migrasi produksi: push commit ke `ops/db-migrate` → PO approve environment `db-production` (runbook neon.md).
  Token agent tidak bisa approve deployment (403) — harus PO di UI.
- PostgreSQL uji lokal: `PG_DEV_DIR=/var/tmp/erp-pg eval "$(scripts/dev_pg.sh)"` — jangan di bawah `/tmp/claude-0`
  (izinnya berkala kembali ke 700 → server crash).
- GitHub **tidak menjalankan workflow `pull_request` bila PR konflik** (`mergeable_state: dirty`) → selesaikan konflik
  (merge develop ke branch), bukan close/reopen.
- CI `backend`: uji migrasi naik/turun memakai DB bersih `erp_migrate` (data test berisi user ber-MFA membuat
  downgrade `0005` menolak, sesuai ADR 0007). Uji lokal juga di DB bersih.
- Operasi agent: routine UI sesi baru (lihat `.agent/ROUTINES.md`): work run 00:07 & 18:07, Sab–Min 05:07/10:07/15:07, laporan 04:47.
