# STATE — status terkini proyek
> Diperbarui setiap checkpoint oleh PM Agent. Maks. 150 baris; ganti isi lama, jangan menumpuk riwayat.

**Diperbarui:** 2026-12-26 01:10 WIB (run 2026-12-26T0011, Sabtu — normal; PR #168 & #170 merged)
**Fase aktif:** 1 — Platform Inti · **Mode:** active
**Batas pemakaian:** berhenti bila mingguan ≥ 65% Sen–Jum; Sab–Min WIB s.d. 100% (keputusan PO 25 Nov). Terakhir: mingguan 6% (30 Nov 20:42 WIB).

## Selesai
- Fase 0 lengkap; P1 selesai/merged s.d. 5 Des: #2 fondasi data (ADR 0004), #36/#37/#47 tenant ORM & FK komposit, #3 A
  (migrasi 0001 org), #10 ports+jobs (ADR 0005), #4 auth (ADR 0006), #59 outbox email, #12 lampiran (ADR 0009), #5 MFA,
  #6 RBAC A, #9 audit A (ADR 0010, partisi bulanan), #15 penomoran (ADR 0011), #8 registry modul A (ADR 0012),
  #7 harness isolasi (rute bisnis baru WAJIB IsolationSpec), #72 (3)(5), #18 A, #19 design system. Detail: git log/ADR.
- #71 P1-11b (PR #116, merged 17 Des `02b9d8f`): lampiran pakai `require_permission` (`core.attachments.view`/`create`)
  + izin induk (`org.company.view`/`edit`, DataScope); jalur attachment_id 404 seragam; router di `app/modules/attachments/`;
  `FAIL_CLOSED_PLACEHOLDERS` kosong; ADR 0009 addendum. Sisa follow-up #69: `stat`/HEAD storage, kuota saat restore (belum ada issue).
- #87 GC lampiran (`enqueue_gc_for_active_tenants` belum dijadwalkan); #88 prune `auth_throttles`.
- #21 B1 (PR #106, merged 9 Des `40b49a8`): saved view (`SavedViewStore` localStorage), group by, lookup referensi. Sisa #21: panel nyata, metadata backend, Recycle Bin UI.
- #17 B web (PR #108): lonceng top bar, `/notifications` (+preferences), `safeLink`. #18 B2 (PR #103): bahasa/zona waktu web. Status "Vercel" `pending` — abaikan saat merge.
- **Merged PO 14 Des** (Neon dibebaskan, PR #113 prune preview usang sebelum smoke/db-migrate): PR #74 (tenant di token,
  migrasi `0008`), #80 (Recycle Bin, migrasi `0012`), #97 (API org + `X-Company-Id`), #100 (API menu/konfigurasi modul),
  #96 (pemilih tenant web). Head migrasi develop = `0012`. **Neon produksi belum dimigrasi ke head** (push `ops/db-migrate` → PO approve).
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
- **Merged 19 Des (run 1511):** #130 ikon manifest (#8), #129 purge lampiran/logo (#125 ditutup; follow-up: hapus baris rejected
  oleh maintenance; GC logo lama selesai di #158), #127 API approval (#16 B1; nit: scope.all buat alur company ≠ aktif), #131 halaman
  kurs `/settings/exchange-rates` (#18; form selalu tampil, belum filter company), #132 inbox approval `/approvals` + menu manifest
  `approval.inbox` (#16 B2; pengaju tampil UUID pendek — API belum kirim nama; belum filter/`/history`), #133 form alur `/settings/approval-flows` (#16; kondisi
  route JSON mentah, level draf belum bisa diedit/hapus, daftar alur 1 halaman/100).
- **Merged 19 Des (run 1811):** #134 (`e330309`) `BranchService.business_date_for` (zona branch → company), `business_date`
  menolak datetime naive → **#18 ditutup**. #135 (`aaa313e`) `InboxItem.submitted_by_name` via `iam.member_display_names`
  (hanya member tenant). Sisa #16: nama di detail request, email, HR, admin-cancel, filter/`/history`.
- **Merged 20 Des (run 0011):** #136 (`4f6e85a`) halaman `/settings/modules` (#8; toggle tenant/company, core terkunci, konfirmasi).
  #137 (`9f906cf`) `submitted_by_name` di detail request + `actor_name` di aksi/`/history` + filter `document_type` inbox, web `/approvals`
  (#16; nit: test campuran jenis, empty-state filter). #138 (`8797a58`) pemilih company nyata (`GET /org/companies`, simpan per tenant,
  `X-Company-Id` global hanya origin sendiri, bukan auth/daftar company) (#3; nit: fetch ganda saat company pertama, pemilih cabang belum ada).
- **Run 0511 (20 Des):** #140 (`730f7f7`) halaman `/org/companies` (#3; daftar NPWP disamarkan, tambah/ubah PATCH+If-Match,
  `CompanyContext.reload()`; NPWP terisi tak bisa dikosongkan lewat UI). #141 `/org/branches` & `/org/warehouses` (#3; cabang opsional
  di gudang, `branch_id` dikirim hanya bila berubah; merged `3430c7b`). Tanpa hapus/filter (backend belum ada).
- #142 ADR 0019 metadata list/form generik (Diusulkan; UI-META-1..5). #144 select jenis dokumen inbox (#16 nit).
- #143 (`bd877d2`, #3): `q` (code/nama, ILIKE+ESCAPE, maks 100) di daftar company/cabang/gudang + `branch_id` gudang; web cari+filter
  cabang. QA PWN (nit: request ganda saat ganti company). Urutan cabang/gudang tanpa company_id kini (code, id).
- **Run 0011 (21 Des):** #146 (`41052ce`, #145 ditutup) UI-META-1: `framework/ui_meta.py` (`ModelUI`/`FieldUI`, registry,
  `build_meta`, meta-test), `__ui__` org.company/branch/warehouse, kunci i18n `model.org.*`. QA PWN (nit: `_has_tenant_index`
  terima kolom di posisi mana pun → uji EXPLAIN di #147; cek `endpoints.base`). Tanpa migrasi/route.
- **Run 1811 (21 Des):** #149 (`52b15a0`, #147) UI-META-3 `framework/list_query.py` (filter/sort/total/groups, 422
  `list.field_not_allowed`), adopsi list org. Nit: `in` pemisah koma, `filter[cf.*]`, label grup, test read_perm tanpa izin.
- **Run 1811 (22 Des):** #153 (`1258956`, #9 B) audit `login` per tenant di `audit_log` tenant tujuan (login ber-tenant, MFA verify,
  switch-tenant; `details.via`), transaksi sama → fail-closed; `from_tenant_id` hanya di security_events; ditolak → tanpa audit.
  `_log_switched` → `_record_tenant_entry`. ADR 0010 addendum C. Security PWN (nit diperbaiki). Lokal 1106 test hijau. Tanpa migrasi.
  Sisa #9 (kembali `status:ready`): retensi per paket; API audit di PR #98.
- **Run 0011 (23 Des):** #155 (`2fb7904`, #154) log JSON PRD §10.6 (`request_id`/`tenant_id`, redaksi, `X-Request-ID`, access log
  uvicorn mati, `hide_parameters`, `event=audit.write_failed`). Follow-up: redaksi exception lain; Sentry (DSN, PO).
- **Run 1811 (23 Des):** #158 (`6717b53`, #157 ditutup) GC logo lama: `CompanyService.update` mengganti/mengosongkan `logo_key`
  → kunci lama dijadwalkan GC (`release_replaced_storage_key`, baris `rejected` alasan `replaced`), kunci terjadwal tak bisa
  dipasang lagi (422), rujukan record di Recycle Bin menahan GC (juga purge). ADR 0013 addendum. Sec PWN, QA PASS. Tanpa migrasi.
  Follow-up: verifikasi objek ada (`stat`/HEAD, #69) sebelum `logo_key` diterima.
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
## Dalam review / menunggu
- **#165 ADR 0020 Diterima** (PO 25 Des): Trial 14 hr/5 user/1 co/2 cab/2 gdg/200 MB; tenant lama `business`; audit lihat 90 hr,
  simpan fisik min 1 thn; baca-saja +profil/password/MFA/paket; arsip 30 hr→purge manual; user suspend tak dihitung.
  Tugas lanjutan: 1 (#167) & 2 (#169) selesai; 3–11 belum ada issue. Sebelum penegakan (3–6): tenant dari provisioning
  perlu baris `tenant_plans` (paket default → PO). Job partisi audit (8) tak mendesak (partisi s.d. 2028-12; butuh jalur owner).
- **PR #151** (#150 UI-META-2, `needs-po`): `GET /api/v1/meta/models/{key}` (modul core `meta`, `require_member` + izin view
  entitas + modul aktif; 404 `meta.model_unknown` identik), ETag lemah/304, port `CustomFieldSource` no-op, harness isolasi
  `no_permission_status` + rute member di mode tenant. QA PWN. **CI gitleaks gagal** (generic-api-key false positive di
  `meta/service.py` `access.company_id`); agent tidak mengubah kode/ignore untuk menghindari pemindai → opsi di komentar PR.
- #72: sisa hanya item (4) keputusan PO (scope aktor saat beri role; rekomendasi Opsi A) → label `needs-po` (19 Des).
- **PR #128** (#65, `needs-po` — model keamanan): `POST /iam/members/{id}/suspend|reactivate` (`iam.member.edit`), Owner
  hanya diubah Owner, Owner aktif terakhir 409 `iam.last_owner` (juga `assign_roles`, dulu 403), non-Owner tak bisa ubah
  status/scope member berizin lebih. Tanpa migrasi. Security PWN 2 putaran, CI hijau. Nit: test guard di set_member_scopes, ORDER BY lock.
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
1. PO putuskan #128, #82, #94, #98. Merge → sambung ulang yang lain (migrasi #82 `0013` harus disambung ke head `0018`).
   ADR 0020 tugas lanjutan 3–8 setelah PO putuskan paket default provisioning; #171 nit.
2. #16 sisa (tautan email, HR, admin-cancel); #65 sisa (undangan — wajib `_guard_within_actor`; aktif/nonaktif; Owner hanya oleh Owner).
3. Adapter storage nyata (S3-kompatibel; biaya/layanan → PO); route local-storage dev selesai (#162). Frontend: halaman nyata rute menu (iam, penomoran — perlu API HTTP dulu, audit setelah #98); UI `settings` company. Pemilih cabang
   butuh desain konteks cabang di backend (belum ada `X-Branch-Id`) — perlu architect dulu.
4. #21: UI-META-2 di PR #151 (tunggu PO), lalu UI-META-4/5 (list/form generik web);
   #26 signup; #22/#23 generator (menunggu #14/PR #82).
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
- Paket default tenant hasil provisioning (A: trial via `platform_start_trial`, rekomendasi untuk self-service / B: business
  untuk pilot buatan platform lewat CLI) + backfill `core.plan.view` ke Admin tenant lama (A: migrasi, rekomendasi / B: biarkan).
- Angka paket Starter/Business (sementara di `app/core/plans/catalog.py`).
- PR #151 gitleaks false positive: A tambah fingerprint `.gitleaksignore` (rekomendasi) / B refactor baris / C merge abaikan cek.
- PR #128 (#65 suspend member + guard Owner): Opsi A merge (rekomendasi) / B ubah perilaku.
- #72 (4): batasi pemberian role ke scope aktor (Opsi A, rekomendasi) / terima & catat di ADR 0008 (Opsi B).
- PR #82, #98, #94: disambung ulang, CI hijau — siap diputuskan PO (merge).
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
- Operasi agent: routine UI sesi baru (lihat `.agent/ROUTINES.md`): work run 00:07 & 18:07, Sab–Min 05:07/10:07/15:07, laporan 04:47.
