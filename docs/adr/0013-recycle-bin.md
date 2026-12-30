# 0013 — Soft delete berantai, Recycle Bin, restore & purge

**Status:** Diusulkan (5 Des 2026) · **Rujukan:** issue #11, PRD §7.7 CORE-REC-01..06, ADR 0004, ADR 0008, ADR 0010

## Konteks
Hapus record bisnis harus dapat dipulihkan (termasuk anak yang ikut terhapus), tidak merusak data saat restore
bentrok, dan hapus permanen hanya lewat jalur terkontrol (retensi, permission terpisah, tercatat di audit).

## Keputusan
1. **Delete = soft delete** (`TenantRepository.soft_delete`): kolom `deleted_at/deleted_by/delete_batch_id` dari
   `BaseRecord`. Model mendeklarasikan anak yang ikut terhapus lewat `__recycle_children__ = ("tabel_anak",)`
   (kolom FK dicari dari `tenant_fk` anak); semua anak aktif (rekursif) memakai `delete_batch_id` yang sama.
2. **Terposting tak bisa dihapus (REC-06):** `__posted_statuses__` (+ `__posted_column__`, default `status`) atau
   metode `is_posted()`; hapus induk/anak terposting → `RecordPostedLocked` (422, `record.posted_locked`) sebelum
   apa pun diubah. **Dikecualikan dari purge:** `__purge_exempt__ = True` → `PurgeExempt` (422, `recycle.purge_exempt`);
   anak yang dikecualikan juga menahan purge induknya. Anak sebuah dokumen terkunci bersama dokumennya (ADR 0021 §10).
3. **Layanan** `RecycleBinService` (`app/framework/recycle.py`, tidak commit): `list_deleted` (per model atau global;
   filter modul, teks `__recycle_search__`, penghapus, rentang waktu, batch; terbaru dulu; model tanpa hak SELECT
   dilewati di mode global), `restore`/`restore_many`, `purge`/`purge_many`, `purge_expired`.
4. **Restore berantai & konflik:** restore induk memulihkan anak dengan `delete_batch_id` yang sama (anak yang dihapus
   terpisah tetap di bin). Tiap restore berjalan dalam **savepoint**; unique parsial (`WHERE deleted_at IS NULL`)
   dicek DB → `RestoreConflict` (409, `recycle.restore_conflict`); memulihkan anak saat induk masih terhapus →
   `RestoreParentDeleted` (409, `recycle.parent_deleted`). Gagal = seluruh perubahan record itu batal. `restore_many`
   atomik per item dan melaporkan kode error per item. Tenant lain / di luar scope / belum terhapus = 404.
   **Scope tulis (#241):** restore dan purge memakai aturan scope yang sama dengan hapus. Record yang terlihat tetapi
   tak boleh dihapus pengguna itu (mis. company bagi pemegang scope cabang saja) → `ScopeDenied` (403, `scope.denied`).
   Cek berlaku pada record yang diminta; anak sebatch mengikuti induknya, sama seperti saat dihapus.
5. **Purge = DELETE fisik lewat ORM** (`session.delete`), anak terhapus dulu lalu induk. Hanya untuk tabel yang
   mengizinkan DELETE bagi `app_runtime` (dicek runtime `has_table_privilege`; mis. `attachments`, `number_series`,
   `tenant_modules`, `users` ditolak: `PurgeUnsupported`, 422). Tidak ada GRANT baru. Anak aktif / belum lewat retensi /
   FK lain menahan purge (`PurgeBlocked`, 409; savepoint). **Audit:** aksi baru `purge` (migrasi `0012` mengganti CHECK
   `ck_audit_log_action`; recorder menandai instance lewat `session.info[PURGE_INFO_KEY]`); delete/restore memakai
   aksi otomatis yang sudah ada. Lampiran yang tersembunyi/pulih bersama induknya memakai UPDATE massal, jadi dicatat
   sebagai **satu baris ringkasan** (`entity_type = attachments`, `details`: induk, batch, jumlah) (#241).
   **Job purge** membatasi tunggu kunci 3 detik dan melewati record yang sedang dikunci/diubah transaksi lain
   (dihitung `skipped`, dicoba lagi run berikutnya), bukan membatalkan seluruh run tenant (#241). Record yang
   tertahan tidak menyumbat antrean: run berjalan berhalaman sampai 200 record per model berhasil di-purge atau 5 menit
   terlewat (lease job 15 menit) (#248). Jumlah yang dilewati dicatat sebagai WARNING. Anak yang terhapus
   sebatch dengan induknya hanya di-purge **lewat induknya**, jadi induk yang dilewati/tertahan tetap bisa dipulihkan utuh.
   Karena itu induk ber-`__recycle_children__` wajib recyclable dan bisa di-DELETE (atau `__purge_exempt__`); dijaga test.
   **Pengaturan mengikuti induknya (#323, migrasi `0032`):** seri nomor (+ counter), alur persetujuan (+ versi, jalur,
   jenjang), kurs, modul per company, definisi field kustom, dan cakupan akses anggota memakai FK `ON DELETE CASCADE` ke
   company/cabang/gudang. DB menghapusnya bersama induk yang di-purge, dan trigger menolak DELETE induk yang belum masuk
   Recycle Bin. `app_runtime` tetap tanpa DELETE pada tabel pengaturan (`iam_*` sejak migrasi `0033`, #408). Tiap tabel dicatat sebagai satu baris ringkasan `purge` (`details`: induk,
   jumlah). Dokumen, pengajuan persetujuan, dan data modul tetap `RESTRICT`: purge ditolak dan `errors[].loc` menyebut
   jenis data yang menahan (`["used_by", "contacts"]`). Tabel baru yang merujuk company/cabang/gudang otomatis menahan;
   daftar tabel CASCADE dikunci test. Anggota yang semua cakupannya hilang tidak punya akses data (`scope_all` tetap false)
   dan, seperti anggota tanpa cakupan lainnya, terlihat oleh semua admin anggota (ADR 0008).
   **Data pribadi:** key untuk penyamaran audit dibaca **sebelum** DELETE, karena definisinya bisa ikut terhapus. Tanda
   `personal` milik company yang di-purge dipindah ke definisi lain dengan key yang sama, karena berlaku se-tenant.
6. **Retensi & job:** `Settings.recycle_retention_days` (default 30, env `RECYCLE_RETENTION_DAYS`), dapat ditimpa per job
   (`payload.retention_days`). Handler `recycle.purge_expired` (`job_handlers`) memanggil `purge_expired` untuk tenant
   konteks job; `enqueue_purge_job(queue)` lewat port `JobQueue` (kunci idempotensi per hari UTC). Penjadwal harian
   per tenant (yang memanggil enqueue) menyusul bersama job runner terjadwal.
7. **Permission:** modul `recycle` (core) — `core.recycle.view`, `.restore`, `.purge` terpisah; template Admin
   mengecualikan `*.*.purge` (ADR 0008), Owner menerima semua.

## Perbaikan review keamanan (PR #80)
- **Opt-in:** hanya model dengan `__recyclable__ = True` yang dapat di-list/restore/purge; lainnya = `recycle.entity_unknown`
  (identik dengan tak ada). Model IAM, enablement, auth, penomoran **tidak** recyclable (restore lewat bin akan melewati guard
  IAM: self, owner, last-owner, within-actor) — meta-test menjaganya. Kini opt-in: `Company`, `Branch`, `Warehouse`.
- **Otorisasi per entitas:** `RecycleBinService(session, permissions=<AccessContext.permissions>)` (kosong = ditolak). view =
  `core.recycle.view` + view entitas; restore/purge = `core.recycle.restore|purge` + delete entitas. Kode entitas dari
  `__recycle_permissions__` atau konvensi `<modul>.<tabel>.<aksi>` bila terdaftar; tak terpetakan = ditolak (fail-closed).
  Modul non-core harus aktif (`ModuleService`). Mode global melewati entitas tanpa izin. `purge_expired` hanya untuk
  `RecycleBinService.system(...)` (job).
- **Purge:** `ensure_deletable` dicek ulang; anak di luar scope menahan purge (`PurgeBlocked`). **Restore:** induk harus aktif
  dan dalam scope (pesan sama untuk terhapus/di luar scope); pemetaan FK komposit hanya pada kolom yang merujuk `id` induk.
- **Retensi job:** payload hanya dapat memperpanjang (`max(payload, setelan)`).

## Konsekuensi
- Anak harus dideklarasikan eksplisit di model induk; modul bisnis baru wajib mengisi `__recycle_children__`,
  `__posted_statuses__`, `__purge_exempt__` sesuai domain.
- Listing global menggabung hasil per model di memori (cukup untuk bin; keyset lintas model ditunda).
- Rollback downgrade `0012` memasang CHECK lama `NOT VALID` (baris `purge` yang ada tetap; RLS FORCE & append-only).
- Ditunda: penjadwal harian, retensi per tenant (tabel
  pengaturan tenant belum ada), REC-07 (versi sebelumnya, P2).

## Addendum — kontrak API HTTP (issue #21)
Router `app/modules/recycle/controllers.py`, prefix `/api/v1/recycle-bin`; company aktif lewat `X-Company-Id`, scope data
aktor dipakai service (company/cabang di luar scope tak terlihat).
- `GET /recycle-bin?model=&page=&page_size=` — `core.recycle.view` (+ izin view entitas; tanpa `model` = gabungan model
  yang boleh dilihat). Item: `model` (nama tabel), `id`, `label` (kolom `__recycle_search__` pertama), `deleted_at`,
  `deleted_by` (UUID), `company_id`, `purge_at` (null = dikecualikan). Paginasi `page`/`page_size` (maks 200) + `has_more`
  (sama dengan currency; keyset lintas model tetap ditunda).
- `POST /recycle-bin/{model}/{id}/restore` — `core.recycle.restore` + izin delete entitas (mis. `org.branch.delete`);
  200 `{model,id,restored[]}` (anak sebatch ikut). Bentrok unique/induk terhapus = 409 (`recycle.restore_conflict`,
  `recycle.parent_deleted`).
- `DELETE /recycle-bin/{model}/{id}` — `core.recycle.purge` + izin delete entitas; 204; audit `purge`; 409/422 sesuai
  keputusan 5.
- `{model}` divalidasi allowlist (`get_model`): tak dikenal/tak recyclable = 404 `recycle.entity_unknown`; record
  tenant lain / di luar scope / tak terhapus = 404 `record.not_found`. Tanpa izin = 403.
- Model opt-in perlu `__recycle_search__` agar baris punya `label` (Company/Branch/Warehouse: `code` lalu nama).
- Paginasi dibatasi `page * page_size <= 5000` (`MAX_WINDOW`); di atasnya 422 `request.invalid`. Listing menggabung
  hasil per model di memori, jadi jendela dibatasi; pencarian lebih dalam lewat filter `model`.
- Company terhapus tetap terlihat di bin walau `X-Company-Id` aktif (model `Company` memakai
  `__active_company_filter__ = False`, scope data tetap berlaku) agar dapat dipulihkan.
- Otorisasi berantai: izin dicek pada record yang dipilih (izin view/delete entitas induk); anak sebatch ikut
  dipulihkan/dipurge tanpa cek izin entitas anak sendiri (anak adalah bagian agregat induk).
- Purge membersihkan lampiran & objek storage (#125, tanpa migrasi/perubahan grant): dalam transaksi purge yang
  sama, `AttachmentRepository.purge_for_parent` menandai SEMUA lampiran record (`attachments.parent_id`) menjadi
  `rejected` (alasan `parent_purged`, tetap soft-deleted; `app_runtime` tak punya DELETE pada `attachments`).
  Objek dihapus GC lampiran (`attachments.gc_pending`, tahap 2) setelah commit; GC kini juga menghapus
  `storage_key` baris `rejected` (hanya kunci milik tenant konteks). Pemetaan model→`parent_model` lewat atribut
  model `__attachment_parent__` (Company: `org.company`); kolom kunci storage lain (`__purge_storage_keys__`,
  Company: `logo_key`) dijadwalkan lewat baris `rejected` baru berisi `storage_key`-nya. Fail-closed: lampiran ada
  tetapi model tak memetakan `__attachment_parent__` (atau tak cocok) → `recycle.purge_attachments_unmapped`
  (422), purge dibatalkan. GC mengulang hapus objek sampai berhasil, lalu menandai barisnya
  `objects_deleted_at` (ADR 0009 addendum #319).
  Keamanan kunci: `companies.logo_key` wajib berprefiks `t/<tenant>/logos/<company_id>/` (`__storage_key_prefixes__`,
  422 `request.invalid` saat tulis); purge hanya menjadwalkan kunci berprefiks itu yang tak dirujuk lampiran hidup
  atau record hidup lain (logo bersama); selain itu dilewati dan di-log tanpa kunci. Metadata lampiran terpurge
  dikosongkan (`filename="purged"`, `sha256`/`content_type` null; `filename`/`sha256` diredaksi dari audit), jadi
  baris tersisa tanpa data pribadi. Penghapusan baris itu oleh peran maintenance setelah `objects_deleted_at` terisi =
  follow-up. `CompanyService.soft_delete` memanggil `soft_delete_for_parent` (lampiran ikut satu batch).
- Kunci storage yang **diganti/dikosongkan** saat update (#157): `release_replaced_storage_key` (dipanggil
  `CompanyService.update` di transaksi yang sama, setelah UPDATE ber-versi; nilai lama dibaca pada `expected_version`)
  menjadwalkan kunci lama lewat baris `rejected` alasan `replaced` dengan aturan yang sama (prefiks kolom, tak dirujuk
  record/lampiran hidup). Kunci yang sudah tercatat di baris `rejected` tak bisa dipasang lagi (422 `request.invalid`),
  agar GC tak menghapus objek yang kembali dirujuk.
  Konsekuensi: pemegang izin ubah company kini menghapus objek logo lama secara permanen (tanpa undo Recycle Bin).
  Rujukan record lain di Recycle Bin juga menahan penjadwalan. Follow-up: verifikasi objek ada (`stat`/HEAD
  storage, #69) sebelum `logo_key` diterima, agar kunci karangan tak menambah baris GC.

## Addendum: unggah logo company (CORE-ORG-01)

- Alur: `POST /org/companies/{id}/logo/upload-url` (`org.company.edit`, scope penuh company sama dengan PATCH) →
  klien PUT langsung ke storage (URL berlaku 60 dtk, mengikat content type dan ukuran) → `PATCH` company dengan `logo_key` +
  `If-Match`. Pratinjau: `GET .../logo/download-url` (`org.company.view`, URL singkat, `Content-Type` dipaksakan dari
  ekstensi,
  `Content-Disposition: inline; filename="logo.<ext>"` + `nosniff`).
- Kunci selalu dibuat server: `t/<tenant>/logos/<company_id>/<uuid7>.{png,jpg,webp}`. Hanya PNG/JPEG/WebP (SVG
  ditolak), maks. 1 MiB.
- Menutup follow-up #69 untuk logo: sebelum `logo_key` baru diterima, `stat` (ada, ukuran, content type) lalu magic
  bytes (hanya 16 byte awal, `get(max_bytes=…)`) harus cocok dengan ekstensi → 422 `org.logo_missing` / `org.logo_too_large` / `org.logo_type_not_allowed`.
- Keterbatasan: (1) berbeda dari lampiran, objek tidak disalin ke kunci final, jadi URL PUT yang belum kedaluwarsa
  (60 dtk, `LOGO_UPLOAD_URL_TTL_SECONDS`) masih bisa menimpa isi setelah verifikasi (ukuran/tipe tetap terikat URL; tipe respons dipaksa);
  (2) unggahan yang tak pernah dipasang (atau ditolak) menjadi objek yatim, belum ada GC-nya.

## Alternatif
- Cascade otomatis dari semua FK: menghapus anak yang seharusnya memblokir (`RecordInUse`) → ditolak, eksplisit dipilih.
- Menghapus pengaturan lewat service tiap modul saat purge (#323): butuh GRANT DELETE ke tabel pengaturan (atau fungsi
  SECURITY DEFINER per modul), padahal hak itu hanya diperlukan saat induknya hilang → ditolak; CASCADE per FK dipilih.
- GRANT DELETE ke semua tabel agar purge universal: melemahkan append-only/soft-delete-only tabel sensitif → ditolak.
- Purge tanpa aksi audit khusus (`delete`): tak membedakan soft delete dan hapus permanen → ditolak.
