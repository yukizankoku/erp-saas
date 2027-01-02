# STATE — status terkini proyek
> Diperbarui setiap checkpoint oleh PM Agent. Maks. 150 baris; ganti isi lama, jangan menumpuk riwayat.

**Diperbarui:** 2027-01-02 WIB (run 2027-01-02T1011 terjadwal; #458, #427, #425)
**Fase aktif:** 2 — ERP inti (rancangan: ADR 0023, backlog #420–#436, #439, #441; sisa Fase 1: #419) · **Mode:** active
**Batas pemakaian:** berhenti bila mingguan ≥ 65% Sen–Jum; Sab–Min WIB s.d. 100% (keputusan PO 25 Nov). Terakhir: mingguan 6% (30 Nov 20:42 WIB).

## Selesai
- Fase 0 lengkap; P1 selesai/merged s.d. 5 Des: #2 fondasi data (ADR 0004), #36/#37/#47 tenant ORM & FK komposit, #3 A
  (migrasi 0001 org), #10 ports+jobs (ADR 0005), #4 auth (ADR 0006), #59 outbox email, #12 lampiran (ADR 0009), #5 MFA,
  #6 RBAC A, #9 audit A (ADR 0010, partisi bulanan), #15 penomoran (ADR 0011), #8 registry modul A (ADR 0012),
  #7 harness isolasi (rute bisnis baru WAJIB IsolationSpec), #72 (3)(5), #18 A, #19 design system. Detail: git log/ADR.
- #71 lampiran via `require_permission` (PR #116); #87 GC lampiran; #88 prune throttles; #21 B1 saved view (PR #106);
  #17 B web notifikasi (PR #108); #18 B2 bahasa web (PR #103). Sisa #69: `stat`/HEAD storage. Status "Vercel" `pending` — abaikan.
- **Merged PO 14 Des:** PR #74 (tenant di token, migrasi `0008`), #80 (Recycle Bin, migrasi `0012`), #97 (API org + `X-Company-Id`), #100 (API
  menu/konfigurasi modul), #96 (pemilih tenant web). Head migrasi develop = `0040`; Neon produksi = `0031`; run 52913681137 (`0032` + `0033`) menunggu PO approve, `0034`–`0040` menunggu izin PO.
- #18 kurs & mata uang (PR #101/#118/#119, ADR 0016, migrasi `0014`), #17 A notifikasi (PR #104, ADR 0017, migrasi `0015`), #8 B menu web (PR #121), #65 profil (PR #122, migrasi `0016`).
- #16 approval bagian A (PR #123, ADR 0018, migrasi `0017`: 6 tabel RLS FORCE, `approval_actions` append-only): hook `__approval__` + `approval_status` milik
  engine (409 `record.approval_pending`). Default fail-closed: tak ada route cocok → 422 `approval.no_route` (auto-approve hanya bila
  tak ada flow), self-approval dilarang + empat mata, jabatan/atasan → 422. Sisa #16: email, HR.
- **19–26 Des:** Recycle Bin, approval API/inbox/alur, **#18 ditutup**, `/settings/modules`, pemilih company (`X-Company-Id` hanya origin sendiri), halaman org (ADR 0019),
  UI-META-1/3, audit `login` per tenant, halaman paket, penomoran, seri unik (migrasi `0019`). Sisa: Sentry (PO), GC unggahan logo yatim, guard GUC 42501 (#171). Detail: git log/ADR.
- **Sesi PO 26 Des (run 2026-12-26T1559, manual):** #151, #82 (migrasi `0013`), #94, #98, #128, #193 (ADR 0020 Keputusan PO 8–10, migrasi `0020`; offline `--sql`
  melewati sinkronisasi role), #195 (#72 butir 4: batas scope aktor saat memberi akses), #196 (trial 30 hari, migrasi `0021`). Detail: git log/ADR.
- **Run 26 Des 1852 – 27 Des 0511:** #203 semua penulis IAM ambil advisory lock `iam_authz:<tenant>` PERTAMA (ADR 0008); #204, #205 meta memuat field kustom;
  ADR 0020 tugas 3–6, 8A, 10B: kuota (`framework/plan_quota.py`), mode baca-saja (`allow_when_read_only`/`allow_when_archived` + meta-test), retensi audit
  (`visible_since` wajib di `AuditService`), allowlist modul, banner. Web: pakai `isForbidden`, jangan `status === 403` (`plan.read_only` bukan larangan izin).
- **Run 27 Des:** halaman `/audit` (#228), `ListView`/`FormView` dari API meta termasuk `cf.*` (#230, #244–#246), anggaran JS awal ≤ 200 KB + chunk lazy ≤ 100 KB (#233),
  guard flush kuota (#235, `PlanQuotaNotChecked`; `bulk_*` dilarang di `app/`), kuota lampiran `pending`/restore (#237, #240), job purge (#249, #253), tiket unggah 15 menit (#250),
  scope restore/purge (#252), `scripts/plan.py lifecycle` (#255; `notify(dedupe_key=...)` WAJIB dari handler job), API role dan member (#256, #262, #263, ADR 0008). Detail: git log/ADR.
- **Run 28 Des (0011 terjadwal, 1626 manual PO):** #266 (`c8da03c`, #265 ditutup) web `/iam/roles`; #269 (`e58bbd3`, #268 ditutup) web `/iam/members`: daftar,
  isi role, akses data, suspend/aktifkan (dicoba di browser + backend lokal); izin tulis & paket baca-saja lewat probe `memberAccess`. #270 (`4522a55`, #260
  butir 1 & 3): guard IAM menganggap user nonaktif tanpa izin/scope, suspend cek ulang izin (butir 2 dibiarkan: melonggarkan guard). #272 (#257 ditutup): maks. 50 galat per 422.
  #275 (#13 bagian B1): ekspor xlsx/csv + tombol di `ListView` (`framework/list_export.py`); rute ditandai `allow_when_archived`; kolom redaksi = `exportable: false`. #276 (#273 ditutup): `export_slot` = 1 ekspor/pengguna, 2/tenant, 3/proses, 10/menit; koneksi DB dilepas saat menulis.
  #278 (#271 ditutup, disetujui PO): `DELETE /iam/roles/{id}` + tombol web; 409 selama dipakai anggota/approval/field kustom. Modul yang menyimpan `role_id`: `register_role_usage` + `lock_active_roles`.
- **Run 2026-12-28T1814 (manual, PO "lanjutkan"):** #13 bagian B2 → **#13 ditutup**, ADR 0020 tugas 9 selesai. #279 (backend) `POST <list>/import` + template
  (`framework/list_import.py`; simulasi = eksekusi + ROLLBACK; ADR 0015 B2), migrasi `0022` (izin `org.*.import` untuk Admin lama).
  #280 (web) `records/ImportDialog.tsx`. Daftar baru: pakai `ResourceImport`/`export_resource` (ADR 0021 §4). Berkas dari luar JANGAN dibaca dengan openpyxl (DoS memori): pakai `imx/reader.py`.
## Dalam review / menunggu
- **#286/#285 merged** (panel Riwayat di `FormView`; lanjutan #287 p3; sisa UI-META-5: lampiran/approval/workflow/draf). **#288 merged** (#16 batal oleh pengelola alur). #65 undangan merged (PR #290).
- **#289 merged** `8877a7e` (PR #300, disetujui PO 29 Des): `users.email_verified_at`, migrasi `0024`; reset pertama melepas MFA bila email belum terbukti (ADR 0006 §6).
  `provision_tenant` menolak Owner yang emailnya belum terbukti. **#302 merged** `ac90a39` → **#65 ditutup**: foto profil di DB (`user_photos`, migrasi `0025`, ADR 0008 §12).
- **#22 ditutup** (#303–#305, #308, #309, #312, #313; ADR 0021): `scripts/new_module.py` dari YAML → backend + halaman web generik (`pages/ModelRecords.tsx`), nomor otomatis,
  approval. Modul CRUD baru = tulis `module.yaml`, JANGAN tulis tangan. Record disetujui yang diubah kembali ke draf.
- **Run 2026-12-29T1930 & 2026-12-30T0012:** #315 modul baru untuk semua paket termasuk Trial (PO). #316 (#311 ditutup): isi record disetujui hanya berubah lewat
  `reopen_on_change()`/`keep_approval(record)`. #317 lampiran di setiap sumber daya (`__attachment_parent__`). #321 (`6bcd001`) modul **Kontak** (`modules/contacts`, migrasi `0026`);
  `personal: true|false` wajib di field teks: nilainya tidak masuk log audit. #322 (`31421ad`, #320 ditutup) 409 `record.in_use` untuk semua sumber daya terdaftar (`used_by`, ADR 0021 §4).
  #326 (`a2d9572`, #310 ditutup, PO) penyunting tidak bisa menyetujui (`approval_editors`, migrasi `0027`); riwayat approval butuh izin lihat datanya (ADR 0018 §6).
- **Run 2026-12-30T0155:** #318 field kustom dan #325 pengunggah lampiran sebagai penyunting, keduanya ditutup (ADR 0014 §14: field terbatas hanya diatur Owner/pemegang perannya; tanda `personal` satu arah).
- **Run 2026-12-30T0241:** **#319 ditutup** (#334 `2df292d`, #336 `b5ca035`; ADR 0009 addendum #319): hapus satu lampiran lewat izin baru `core.attachments.delete`
  (migrasi `0029`; ditolak saat menunggu/disetujui), pratinjau gambar/PDF lewat `blob:` (CSP `img-src 'self' blob:`), tanda "Ditambah setelah persetujuan terakhir" dihitung saat dibaca.
  Izin inti baru WAJIB migrasi `grant_to_admin_roles` + didaftarkan di `test_admin_sync_migration.py`.
  **#327 ditutup** (#338 `081f1ed`): halaman Persetujuan memakai `documentTypeName`, bukan kode; alur ganda = 409 `approval.flow_exists`.
  **#335 ditutup** (#340 `fb7dc63`): berkas dokumen terposting tak bisa dihapus (422); `files_deleted` di detail pengajuan; pemeriksa lampiran tanpa model = startup gagal.
- **Run 2026-12-30T1223:** **#341 ditutup** (#346 `d90990f`; ADR 0021 §10, `framework/documents.py`): baris dokumen (anak `__recycle_children__`, semua tingkat) terkunci saat dokumennya
  terposting/menunggu, dan membuka ulang dokumen disetujui; `version` dokumen naik. Kode yang memposting: `locked(id)` dulu; jurnal balik: `amend_posted(dokumen, "kolom")`.
  FK ke dokumen WAJIB `__recycle_children__` atau `__document_links__` (startup gagal). **#337 ditutup** (#344) nama jenis data di notifikasi. **#324 ditutup** (#345) teks multi-baris ekspor→impor utuh.
- **Run 2026-12-30T1313:** #349 (ADR 0006): web memakai satu klien API per pengguna per tenant; sesi baru lewat `accept()`. #21: draf isian form (#348), hapus massal (#354).
- **Run 2026-12-30T1439:** **#351 ditutup** (#356 `1bfa9bf`, PO, ADR 0008 §13): `GET /org/companies/choices` = kode & nama perusahaan dalam cakupan sendiri untuk semua anggota;
  field baru di sana butuh PO. **#357 ditutup** (#359 `5f5cc0c`, ADR 0010) & **#358 ditutup** (#360 `8ffd9c0`, ADR 0018): Log Audit dan
  halaman Persetujuan tidak mengikuti perusahaan aktif (`NO_COMPANY` di `companyStore.ts`), ada filter perusahaan. `module_enabled(company_id=)` = modul di perusahaan datanya.
- **Run 2026-12-30T1621:** #361 (ADR 0018, cakupan kotak masuk di SQL) dan #353 (ADR 0019: preferensi di `localStorage` WAJIB lewat `auth/userStorage.ts`) ditutup.
- **Run 2026-12-30T1811:** **#367 ditutup** (#369 `3fbe88a`, ADR 0019 §3): saved view di server (`saved_views`, migrasi `0030`, `/api/v1/views`, maks. 50, tak diaudit,
  izin `view` via `meta.service.authorize_model`). Gitleaks positif palsu → tulis ulang baris, bukan `.gitleaksignore`. Sisa #21: view bersama (PO), aksi massal filter, keyset.
- **Run 2026-12-30T1941:** **#365 ditutup** (#371 `9528cff`, ADR 0019): perusahaan aktif di browser per pengguna dan tenant; satu `shellKey` di `App.tsx`.
  **#26 bagian 1** (#374 `ef8dd4d`, ADR 0008 §11): nama yang diisi pelanggan dan dibaca orang luar WAJIB lewat `core.plain_name`, di baris sendiri; undangan menyebut pengundang.
- **Run 2026-12-30T2213:** **#372 ditutup** (#376 `d6413a6`, PO, ADR 0017 §6): email notifikasi hanya ke alamat terbukti (`iam.services.proven_member_email`); nilai isian pelanggan
  dibersihkan saat render, kecuali kunci `EventType.ours` (hanya untuk teks dari kode platform). **#373 ditutup** (#378 `0577c26`) tenant terakhir per pengguna.
  **#370 ditutup** (#379 `87f168b`, ADR 0001): body HTTP maks. 1 MiB, `/views` 64 KiB, rute tanpa akun 16 KiB; rute yang membaca body mentah wajib `max_body_size=SELF_LIMITED` dan batasnya sendiri.
- **Run 2026-12-30T2314:** **#377 ditutup** (#382 `08c9b10`, PO, ADR 0017 §3): notifikasi tanpa izin (`require_member`, `MenuItem.everyone`); kode `core.notifications.*` dilepas dan
  tak dihitung di guard IAM. Rute tanpa izin wajib `Call.ids` di IsolationSpec. **#26** (ADR 0022, PO): backend #385 `a6091bc` (migrasi `0031`; tenant hanya lewat fungsi
  `platform_create_tenant`) dan web #386 `4577740` (`/signup`). Tertutup kecuali `SIGNUP_ENABLED`; `SIGNUP_EMAILS_PER_DAY` di bawah kuota penyedia email. Template email yang bisa dipicu tanpa akun: `register_template(yields=True)`.
- **Run 2026-12-30T2357:** **#384 ditutup** (#388 `a299c3e`, PO, ADR 0022): akun yang emailnya belum terbukti diambil alih lewat `restart_account` (reset dan pendaftaran); `has_account` null
  untuk tautan salinan; Trial 20 undangan/hari. **#383 ditutup** (#391 `414c118`, ADR 0017). **#380 ditutup** (#390 `ba95b0e`): batas tunggu uji web hanya di `test-setup.ts` dan `vitest.config.ts`.
- **Run 2026-12-31T0038:** #389 (ADR 0022), #350 (ADR 0019: metadata `personal: true` tidak ditulis ke penyimpanan browser), #393 (ADR 0006: ubah akun sendiri lewat `_own_user_locked`) ditutup.
- **Run 2026-12-31T0114:** **#397 ditutup** (#403 `f23ffa5`, ADR 0017 §6): email notifikasi 50/hari per kotak surat, 5 per tenant Trial, 10 semua Trial; `EventType.from_platform` bebas; `within_rate` untuk job.
  Kuota 100/hari: pendaftaran 40, undangan Trial 20, notifikasi Trial 10, reset belum terbukti 10. **#400 ditutup** (#404 `801e272`, ADR 0022). **#339 ditutup** (#401 `d82e2c6`, ADR 0009): `records/imageSize.ts`.
- **Run 2026-12-31T0219:** **#323 ditutup** (#409 `e1081a5`, ADR 0013 §5, migrasi `0032`): tabel pengaturan ber-FK CASCADE ke company/cabang/gudang, didaftarkan di `SETTINGS`
  (`test_recycle_settings.py`); dokumen tetap RESTRICT. Baris yang memuat aturan se-tenant (tanda `personal`) dipindah dulu sebelum purge. Induk aktif tak bisa di-DELETE (trigger).
  **#330 ditutup** (#411 `80ebcb7`, ADR 0018 §2-3): nilai `custom.*` tak disalin ke pengajuan; syarat pada field terbatas atau tak dikenal ditolak. Sisa: #410, #408 (hak DELETE `iam_*`).
- **Run 2026-12-31T0422:** **#410 ditutup** (#413 `7d9c088`, ADR 0018 §2): `usage.flows` saat field dibatasi; `condition_hidden` bagi yang bukan pengatur alur. Sebelum rilis
  pertama: pastikan tak ada `custom.*` di `approval_requests.context_snapshot`. **#408 ditutup** (#415 `da32cec`, migrasi `0033`): `app_runtime` tanpa DELETE di `iam_*`; tabel baru yang
  boleh dihapus didaftarkan di `test_iam_delete_grants.py`. Lanjutan: #414 (PO). **#287 ditutup** (#418 `e9897c1`, PO): riwayat perusahaan bagi pemegangnya.
- **Run 2026-12-31T1309:** milestone Fase 1 ditutup (#23), **ADR 0023** (#437 `1c2dbeb`): batas modul Fase 2, data master per perusahaan, jurnal hanya lewat service `accounting`.
  **#420 ditutup** (#438 `5c53f59`, migrasi `0034`): modul `products`; generator: `unique`, `min`, `above`, `example`; aturan modul yang menolak satu isian = `RecordFieldInvalid`.
  **#424 ditutup** (#440 `e5a6b25` bagan akun, migrasi `0035`; #442 `97bd93f` periode, migrasi `0036`): kunci per perusahaan lewat `accounting/locks.py::company_lock`; setiap posting WAJIB
  `ensure_period_open` dalam transaksinya; halaman khusus modul: `pages` di YAML. Isi template akun belum diperiksa akuntan. Migrasi modul WAJIB bernama `*_module_<modul>*`.
- **Run 2026-12-31T1811 (mode hemat):** **#422 ditutup** (#444 `46b00be`, migrasi `0037`, ADR 0021 §3): `kind` + `both`; `contacts.payment_term` (tenant), `contacts.address`, `contacts.person`.
  Fitur generator `parent:` = rincian (`__detail_children__`): ikut hapus/pulihkan induk, `branch_id` diwarisi (kiriman klien 422) dan ikut saat cabang induk berubah; tak menyentuh approval/versi induk.
  `payment_days` lama tetap (label "lama", jangan drop tanpa PO). Lanjutan review security: #445 (p3).
- **Run 2027-01-01T0011 (mode hemat):** #26 sisa panduan perusahaan pertama → **PR #446 merged** `9005132` (web saja): panduan di halaman Perusahaan saat kosong, lalu ke Beranda
  "Langkah awal". `main` di-mount ulang saat company aktif berubah (uji: cari ulang dari `screen`). #25 backup: menunggu PO memilih object storage.
- **Run 2027-01-01T1811 (mode hemat):** #445 R2+R3 → **PR #448 merged** `7d5eea4` (security LULUS): field `personal: true` tidak masuk `__recycle_search__` (generator, ADR 0021);
  backfill 0037 kini SQL set-based (UUIDv7 di SQL seperti 0031) sehingga `--sql` offline ikut menulisnya. **R1 (izin rincian saat hapus induk) → `needs-po`** (opsi A rekomendasi).
  Catatan security: `contacts.name` `personal: false` tetap dicari — kontak perorangan? (tanyakan PO bila relevan).
- **Run 2027-01-02T0011:** **#274 ditutup** (#450 `3bb25f5`, ADR 0015 B1/0020 §6): `GET /api/v1/meta/exports` (`allow_when_archived`) + bagian Unduh data di `/settings/plan` untuk tenant arsip;
  `plan.read_only` di layar itu = galat. **#247** butir 1-3, 5 (#452 `a85850c`, migrasi `0038`, ADR 0009): tiket ditolak tetap memesan kuota selama URL hidup, GC sapu `.upload` & logo tak terpasang; sisa butir 4 (jadwal GC). #449 ditutup: gitleaks positif palsu di commit pertama → PR baru satu commit (riwayat tak boleh ditulis ulang; cek lokal `gitleaks git --log-opts="origin/develop..HEAD"`).
  **#260 ditutup** (#451 `e004fe9`, ADR 0008): aktor tanpa kode tetap harus aktif; `create_role`/`update_role`/`set_role_permissions` mensyaratkan izinnya di service; tulis `/iam/*` 60/menit/pengguna (lintas tenant),
  kecuali suspend member & cabut undangan (pencabutan akses tak boleh 429).
- **Run 2027-01-02T0511:** **#421 ditutup** (#454 `72ff079`, migrasi `0039`, ADR 0023 §3): `products.product_unit`, barcode unik lintas produk dan satuannya (trigger), konversi lewat `products/conversion.py`;
  generator: `unique_together` (semua fieldnya wajib isi).
  **#425 bagian 1** (#455 `a0e9df3`, migrasi `0040`, ADR 0023 §4): jurnal hanya lewat `JournalService.post/reverse` (tanpa commit; akses perusahaan dan cabang tugas pemanggil), peran akun `AccountRoleService`; trigger menolak
  jurnal timpang atau perubahan jurnal terposting. Butuh seri `accounting.journal` buatan admin. **#427 PR-1** (#456 `6433008`, **ADR 0024**): dokumen + baris satu flush lewat `ModelUI(lines=LinesUI(...))`, kait `prepare_lines`.
- **Run 2027-01-02T1011:** **#458 ditutup** (#459 `d49d574`, ADR 0024): isian angka web WAJIB lewat `records/NumberInput.tsx` + `records/decimal.ts` (ikut bahasa pengguna, tanpa float); nilai API tak ditafsir ulang.
  **#427 PR-2** (#460 `adb212d`, ADR 0024 §6): generator `lines` dan `computed`; kolom `computed` dideklarasikan di `ModelUI`/`LinesUI`, dikosongkan sebelum `prepare_lines` dan wajib diisi (startup menolak tanpa override).
- **#165 ADR 0020 Diterima** (PO 25 Des): Trial 30 hr (PO 26 Des, migrasi `0021`; awalnya 14)/5 user/1 co/2 cab/2 gdg/200 MB; tenant lama `business`; audit lihat 90 hr,
  simpan fisik min 1 thn; baca-saja +profil/password/MFA/paket; arsip 30 hr→purge manual; user suspend tak dihitung. Tugas 1–7, 8A, 9, 10A, 10B selesai (`lifecycle` belum terjadwal: butuh secret owner → PO). 8B, 11 belum ada issue. Job partisi audit (8) tak mendesak (partisi s.d. 2028-12; butuh jalur owner).
## Berikutnya (urutan)
0. Pekerja job (`get_job_runner`) belum ada di deployment: pengingat, purge, dan GC hanya mengantre (#248 butir 3, #247).
1. **Fase 2:** jurnal manual backend (#425 bagian 2 = #427 PR-3; branch `feat/425-manual-journal`), lalu #427 PR-4 (tempel Excel, konflik; pembaca angka sudah ada)/PR-5 web; sesudahnya #426 pajak, jurnal penutup tahunan (#425 bagian 3), #439 impor bertingkat, #457, #445 R1 (PO).
   Fase 1: #26 sisa (template industri dan data contoh; panduan selesai #446), #25 backup, #21 sisa (view bersama: PO), #247 butir 4 + #248 butir 3 (penjadwalan GC/purge, menunggu pekerja job). **Menunggu PO:** #441 (izin role bawaan Finance), #414.
   Lalu 8B job `audit.prune_partitions` (jalur owner; tak mendesak s.d. 2027). Penulis IAM baru WAJIB `_serialize_authz_changes` pertama (ADR 0008);
   penambahan record ber-kuota hanya lewat repository/`ensure_capacity` (guard flush menolak selain itu, ADR 0020 §5 + catatan #217).
2. #16 sisa: tautan email, HR. Detail undangan: ADR 0008 addendum. **Sebelum pendaftaran dibuka** (keputusan PO):
   #402 (reset dari banyak akun terbukti), `CLIENT_IP_HEADER` di Vercel, email produksi (HOLD).
3. Adapter storage nyata (S3-kompatibel; biaya/layanan → PO; prasyarat #247); route local-storage dev selesai (#162). Frontend: UI `settings` company. Pemilih cabang
   butuh desain konteks cabang di backend (belum ada `X-Branch-Id`) — perlu architect dulu.
## Keputusan PO (31 Des 2026, chat)
- #395: anggota **tidak boleh** keluar sendiri dari tenant; hanya admin yang menonaktifkan.
## Keputusan PO (26 Des 2026, chat)
- Merge PR #82, #94, #98, #128 (perilaku Owner/last-owner/anti-eskalasi disetujui) & #151 (fingerprint `.gitleaksignore`).
- #72 (4): scope target saat memberi role/scope ⊆ scope aktor (Opsi A). Perubahan member di luar scope aktor juga dibatasi → #194.
- Role Admin template tenant lama disamakan ke template (tambah saja, tanpa purge; risiko izin yang sengaja dicabut kembali diterima).
- Angka Starter (10 user/1 co/5 cab/5 gdg/2 GB/audit 180 hr/import 5.000) & Business (50/5/20/20/10 GB/365 hr/10.000) disetujui.
- Trial 30 hari untuk tenant baru: katalog + migrasi `0021` (baris trial lama tidak diperpanjang); pilot buatan platform → Business lewat `scripts/plan.py`.
## Keputusan PO (4 Des 2026, chat)
- #64: **larangan eskalasi — ya** (aktor non-Owner hanya memberi permission yang ia pegang).
- Email production (Resend, #59 setup, penjadwal outbox): **HOLD** — jangan diminta/diingatkan sampai PO membuka lagi.
- Repo sengaja **public** (Vercel Hobby; menyimpang dari Keputusan #7 PRD) → ditinjau ulang bersama Keputusan #4 sebelum trial publik.
## Keputusan PO (1 Des 2026, chat)
- #50 NPWP company: **Opsi B** — NPWP badan tanpa enkripsi level field (data publik), disamarkan di UI; enkripsi
  tetap wajib untuk NIK/NPWP orang (HR/payroll). #50 ditutup.
- Tenant/company aktif (#3 B): **tenant dikunci di access token** (dipilih saat login / endpoint ganti tenant → token
  baru, cek keanggotaan); **company aktif lewat header `X-Company-Id`** divalidasi ke hak akses user tiap request.
- Penyedia email production: **Resend** → #59. `db-production` Required reviewers aktif.
## Menunggu PO: rilis ke `main`. HOLD (jangan diingatkan): Resend (domain, secret, `MAILER_BACKEND`, `OUTBOX_DISPATCH_SECRET`) & penjadwal outbox.
## Catatan teknis
- Uji web yang memicu muat ulang `ListView`: bungkus pengecekan jumlah GET dengan `waitFor` (CI #230 sempat gagal).
- **Suite backend terbagi (#292, PR #296):** `uv run pytest --shard 1/3` per file, tiap bagian butuh cluster PostgreSQL sendiri (lokal: `PG_DEV_PORT`/`PG_DEV_DIR` berbeda). CI ±6 mnt; check `test` = gabungan
  `suite` + `checks`. File sangat lambat: tambahkan bobotnya di `tests/sharding.py` (`HEAVY`).
- Uji backend akhir di DB **baru** dengan `CI=true`. Tenant test tanpa baris paket = fail-closed: fixture pakai `unlimited_plan` kecuali menguji paket.
- Sesi agent cloud tidak bisa TCP ke Postgres Neon (hanya HTTPS); uji Neon lewat GitHub Actions (`neon-smoke`).
  Migrasi produksi: push commit ke `ops/db-migrate` → PO approve environment `db-production` (runbook neon.md).
  Token agent tidak bisa approve deployment (403) — harus PO di UI.
- **Neon paket gratis: maks. 10 branch.** Cadangan `pre-migrate-*` hidup 7 hari; bila penuh, `smoke` dan migrasi produksi gagal. Menghapus cadangan butuh izin PO.
- Operasi agent: `.agent/ROUTINES.md`. PostgreSQL uji lokal: `PG_DEV_DIR=/var/tmp/erp-pg eval "$(scripts/dev_pg.sh)"` — jangan di bawah `/tmp/claude-0`
  (izinnya berkala kembali ke 700 → server crash).
- GitHub **tidak menjalankan workflow `pull_request` bila PR konflik** (`mergeable_state: dirty`) → selesaikan konflik
  (merge develop ke branch), bukan close/reopen.
- **Header keamanan web (#291, PR #297):** `vercel.json` harus persis sama dengan `scripts/check-web-headers.mjs` (dicek saat build). Skrip/gaya inline diblokir CSP; `vite preview` memakai header itu.
- Uji migrasi naik/turun hanya di DB bersih (user ber-MFA membuat downgrade `0005` menolak, ADR 0007). Nit #171 masih terbuka.
