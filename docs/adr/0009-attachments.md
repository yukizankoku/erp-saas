# 0009 — Lampiran di setiap record

**Status:** Diusulkan (3 Des 2026) · **Rujukan:** issue #12 (P1-11), CORE-ATT-01..04, ADR 0004, ADR 0005
(0007/0008 dipakai PR terbuka; migrasi `0007` perlu rebase setelah #63/#64 merge).

## Konteks
Setiap record bisnis butuh lampiran. Upload file = jalur sensitif: pemalsuan tipe, XSS lewat HTML/SVG,
akses lintas tenant, dan penyalahgunaan penyimpanan.

## Keputusan
1. **Tabel `attachments`** (`app/framework/attachments/`, `BaseRecord`, RLS FORCE, `app_runtime` tanpa DELETE).
   Polimorfik: `parent_model` (kunci registry) + `parent_id` (tanpa FK; integritas via checker). Kolom: `storage_key`,
   `filename` (disanitasi), `size_bytes`, `content_type` (hasil deteksi), `sha256`, `uploaded_by`, `status`
   (`pending` -> `ready` | `rejected`, text + CHECK), `reject_reason`. Kunci objek `t/<tenant>/attachments/<id>` (tanpa nama file).
2. **Alur:** `request_upload` (cek induk `write`, batas per berkas `ATTACHMENT_MAX_BYTES`, kuota tenant = batas paket
   `attachment_bytes` (ADR 0020; dulu `ATTACHMENT_TENANT_QUOTA_BYTES`) atas SUM(ready aktif) + pending belum kedaluwarsa,
   diserialkan `pg_advisory_xact_lock` per tenant; lebih -> `attachment.too_large` 413 / `plan.limit_exceeded` 409,
   dulu `attachment.quota_exceeded` 422) -> signed PUT berumur pendek
   (ukuran dikunci, tipe `application/octet-stream`) -> `confirm_upload` -> `download_url`.
3. **Konfirmasi tidak percaya klien:** tipe dari **magic bytes** (`filetype.py`, tanpa dependensi baru), allowlist:
   PDF, PNG, JPEG, GIF, WebP, OOXML (docx/xlsx/pptx), teks polos. HTML/SVG/XML/skrip/biner lain, serta teks yang diawali
   markup, ditolak (`attachment.type_not_allowed`). Ukuran nyata harus = deklarasi dan <= batas. Gagal -> objek dihapus,
   status `rejected` (di-commit sebelum error). Konfirmasi idempoten; pending > `ATTACHMENT_PENDING_TTL_SECONDS` ditolak.
4. **Unduh aman:** URL GET bertanda tangan membawa `response_headers` (port `ObjectStorage.presigned_download_url`,
   allowlist): `Content-Disposition: attachment; filename="..."; filename*=UTF-8''...` SELALU, `Content-Type:
   application/octet-stream`, `X-Content-Type-Options: nosniff`. Adapter yang tak bisa memaksakannya wajib menolak.
   CSP web (`vercel.json`, #291) hanya mengizinkan origin sendiri: saat adapter storage nyata dipilih, tambahkan host-nya
   ke `connect-src` (unggah langsung dan pratinjau) dan `img-src` (logo), sebagai host persis tanpa wildcard, dan izinkan
   GET serta PUT dari origin web di CORS bucket.
5. **Akses induk:** `ParentAccessRegistry` (deny-by-default: model tak terdaftar = `attachment.parent_forbidden` 403).
   Checker memuat induk lewat repository tenant-scoped (induk tak ada / tenant lain / soft-deleted = 404). Contoh:
   `org.company` (`app/modules/org/attachments.py`). Izin induk: lihat Addendum #71.
6. **Soft delete:** `soft_delete_for_parent` / `restore_for_parent` (batch id induk) untuk dipanggil P1-10; lampiran
   terhapus tak terlihat, tak masuk kuota. Tenant lain tak terpengaruh (RLS + filter).
7. **Router** `/api/v1/attachments/*` (`app/modules/attachments/controllers.py`): `require_permission`, lihat Addendum #71.

## Konsekuensi
- `confirm_upload` membaca seluruh objek (<= batas, default 25 MB) ke memori; port belum punya baca-rentang. Adapter
  vendor (R2/Blob) = gerbang PO; nanti tambahkan `get_range` + checksum dari storage.
- Pending kedaluwarsa & objek yatim belum disapu (butuh job `attachments.sweep`, tindak lanjut). Restore induk dicek kuota (Addendum #238).
- Pemindaian malware tidak ada (di luar P1).

## Alternatif
Deteksi lewat `python-magic`/libmagic (dependensi native, ditolak); inline preview gambar dari server (wajib domain terpisah; lihat Addendum #319 untuk pratinjau di klien).

## Addendum (#71): model izin dua lapis
- **Lapis 1 (lampiran):** `core.attachments.view` (daftar, unduh) dan `core.attachments.create` (minta upload, confirm),
  didaftarkan modul `attachments` (ADR 0008 §3; kosakata aksi tertutup, jadi `create`, bukan `manage`). Dipasang lewat
  `require_permission` (company `optional`); `get_tenant_scope` placeholder dihapus.
- **Lapis 2 (induk):** `ParentAccessChecker.check(session, parent_id, action, caller)` menerima izin pemanggil
  (`Caller`: `permissions` + `scope`, dipenuhi `AccessContext`; framework tak mengimpor `app.modules.*`). Checker
  `org.company`: read -> `org.company.view`, write -> `org.company.edit`. Urutan: permission dulu (`permission.denied` 403,
  induk tidak dimuat, sehingga upload/daftar tak membocorkan keberadaan induk), lalu muat induk tenant-scoped, lalu `DataScope.can_access_company`;
  tak ada / tenant lain / di luar scope -> 404 yang sama. Confirm (write) dan unduh (read) memeriksa induk dari
  `attachment_id` dengan aksi masing-masing, SEBELUM `FOR UPDATE`/status; di jalur ini tanpa izin induk dipetakan ke
  404 sehingga lampiran ada (pending/ready) tak dapat dibedakan dari id acak. Upload/daftar tetap 403.
- `X-Company-Id` aktif TIDAK membatasi lampiran (`__active_company_filter__=False`); batasnya `DataScope` + izin induk.
  Model induk tak terdaftar = 403 `attachment.parent_forbidden` (setelah lapis 1).
- Akses efektif = lapis 1 DAN lapis 2. Modul induk lain meniru checker `org.company`.

## Addendum (#125): purge induk
Purge Recycle Bin (ADR 0013) menandai lampiran induk `rejected` (`parent_purged`) dalam transaksi purge; GC
(`gc.py`) menghapus objeknya, termasuk `storage_key` untuk objek terjadwal di luar skema lampiran (mis. logo
company). Model induk wajib mendeklarasikan `__attachment_parent__` (= kunci registry checker), bila tidak purge
record ber-lampiran ditolak.
Syarat: TTL presigned URL unduh harus lebih pendek daripada retensi GC `rejected` (7 hari).

## Addendum (#161): rute dev untuk URL bertanda tangan
`PUT`/`GET /_local-storage/{key}` (`app/framework/local_storage.py`) melayani URL adapter `local`/`memory`; dipasang
hanya bila `STORAGE_BACKEND` salah satunya dan `ENVIRONMENT` local/test (bukan preview). Tanpa auth: HMAC saja
(tenant dari segmen `t/<uuid>`), gagal = 403 seragam, body > `max_bytes` = 413. Di luar skema OpenAPI. Bukan untuk S3.

## Addendum (#213): batas pending per pengguna
Tiket tanpa PUT tetap memesan kuota sampai `ATTACHMENT_PENDING_TTL_SECONDS`, sehingga satu pengguna bisa memblokir unggahan
seluruh tenant. `request_upload` kini menolak (409 `attachment.pending_limit`) bila byte `pending` belum kedaluwarsa milik
pengguna itu + berkas baru > `ATTACHMENT_PENDING_MAX_FILES_PER_USER` (default 2) x `ATTACHMENT_MAX_BYTES`. Dihitung di bawah
kunci kuota tenant, berlaku juga untuk paket tanpa batas. Berkas kecil dibatasi jumlahnya
(`ATTACHMENT_PENDING_MAX_COUNT_PER_USER`, default 100).
Sisa risiko: bila sisa kuota <= batas ini (atau beberapa pengguna bekerja sama), kuota masih bisa dipesan habis; tiket yang
ditinggalkan baru bebas setelah TTL (diperpendek di addendum #229).

## Addendum (#229): pesanan `pending` dan hapus/restore induk
- `pending` yang ikut terhapus bersama induknya tetap dihitung (kuota tenant dan batas per pengguna) sampai TTL. Sebelumnya
  hapus induk lalu minta unggah lagi memberi URL unggah baru di luar batas. `ready` yang terhapus tetap tidak dihitung.
- Restore induk tidak memulihkan `pending`: barisnya tetap terhapus dan GC mengubahnya ke `rejected` setelah TTL.
- Kunci kuota (`lock_quota`) memakai precheck yang sama dengan kuota paket: READ COMMITTED wajib, `lock_timeout` 3 detik
  (55P03 → 409).
- **TTL `pending` 15 menit** (sebelumnya 1 jam; URL unggah tetap 5 menit): tiket yang ditinggalkan mengunci pengguna paling lama
  15 menit. Dipilih di atas endpoint pembatalan, karena URL PUT tetap berlaku setelah tiket dibatalkan sehingga batal → minta
  lagi memberi URL di luar batas. `Settings` menolak TTL yang lebih pendek dari umur URL unggah + 60 detik.
  Celah serupa masih ada lewat konfirmasi yang ditolak (isi salah): kini dibatasi laju, ditutup bersama adapter storage.
- **Batas laju** 60 tiket per menit per pengguna per tenant (`ATTACHMENT_UPLOADS_PER_MINUTE_PER_USER`), apa pun status
  akhirnya, dihitung di bawah kunci kuota → 429 `attachment.rate_limited` + `Retry-After: 60`. Hanya tiket yang jadi yang
  dihitung: permintaan yang ditolak (409/413) tidak dibatasi lajunya.

## Addendum (#238): restore Recycle Bin memulihkan lampiran
- `RecycleBinService._restore_tree` memanggil `restore_for_parent` untuk model ber-`__attachment_parent__`: hanya lampiran
  `ready` yang terhapus dalam batch induk itu. Lampiran yang dihapus terpisah, `pending`, dan `rejected` tetap terhapus.
- Restore = penambahan (ADR 0020 §5). Byte `ready` yang kembali dicek terhadap `attachment_bytes` paket di bawah
  `lock_quota`; terlampaui → 409 `plan.limit_exceeded` dan seluruh restore record itu batal (tetap di Recycle Bin). Tanpa cek,
  hapus induk → unggah lagi → restore melewati batas paket. Batch tanpa lampiran `ready` tidak dicek.
- Urutan kunci: `plan-quota:*` lalu `attachments-quota`; baris induk lalu baris lampiran (purge mengunci induk
  `FOR UPDATE` lebih dulu, sama dengan restore).
- Induk yang dipulihkan sebelum perbaikan ini tidak diperbaiki otomatis (lampirannya masih terhapus).

## Addendum (#23): lampiran di setiap sumber daya
- Model terdaftar (ADR 0021 §4) cukup menyatakan `__attachment_parent__ = "<kunci>"`. Saat startup
  `register_resource_attachments` memasang `ResourceAttachmentAccess`: izin `view` induk untuk membaca dan `edit` untuk
  mengunggah, diperiksa sebelum induk dimuat (tanpa oracle), lalu modul aktif, scope baca, dan scope tulis. `org.branch`,
  `org.warehouse`, dan semua modul hasil generate memakainya; `org.company` tetap memakai pemeriksanya sendiri.
- `org.company` mengikuti aturan ubah profil company: unggah butuh scope penuh company itu, bukan hanya izin `edit`.
- **Persetujuan:** selama induk `pending`, unggahan ditolak (409 `record.approval_pending`), supaya berkas yang dinilai
  penyetuju tidak bertambah. Induk dikunci sebelum baris lampiran selama konfirmasi, jadi pengajuan yang bersamaan
  menunggu (paling lama 3 detik, lalu 409). Setelah `approved`, unggahan boleh dan tidak menggugurkan persetujuan: berkas
  hanya bertambah (mis. kontrak yang sudah ditandatangani), tidak bisa diganti atau dihapus, dan diberi tanda (#319).
- Konfirmasi di luar scope tulis = 404, sama dengan tiket yang tidak ada.
- **Hapus:** `TenantRepository.soft_delete` menyembunyikan lampiran record itu dan anak-anaknya dengan batch yang sama, jadi
  service modul tidak perlu melakukannya sendiri.
- Metadata mengirim panel `{"key": "attachments", "upload": bool, "delete": bool}` bagi pemegang `core.attachments.view`.

## Addendum (#319): hapus satu berkas, tanda berkas susulan, pratinjau
- **Hapus** (`DELETE /attachments/{id}`): lapis 1 izin baru `core.attachments.delete`, lapis 2 sama dengan mengunggah (izin
  ubah induk + scope tulis). Izinnya terpisah karena menghapus berkas orang lain tidak bisa dibatalkan; peran yang hanya
  punya `create` tidak ikut bisa. Migrasi `0029` memberikannya ke role Admin tenant lama. Ditolak selama induk `pending`
  (409 `record.approval_pending`) atau `approved` (409 `attachment.parent_approved`); jalan keluarnya mengubah data, yang
  mengembalikannya ke draf. Yang menghapus dicatat sebagai penyunting (ADR 0018 §6), dan riwayat dokumennya mendapat satu
  baris `{"attachment": "deleted"}` tanpa nama berkas.
- Barisnya menjadi `rejected` (`deleted`) dan tersembunyi, jadi restore induk melewatinya dan kuotanya langsung bebas.
  Objeknya dihapus tepat setelah commit; yang gagal diulang GC. Nama berkas tetap di baris sampai induknya di-purge.
- **GC** menandai baris yang objeknya sudah hilang (`objects_deleted_at`) setelah umur maksimum URL unggah (1 hari) lewat,
  dan mengulang sisanya tanpa batas umur. Sebelumnya baris yang sama diproses ulang selama 7 hari: di atas 2.000 baris per
  run, sisanya tak pernah tersentuh dan objeknya yatim.
- **Tanda `added_after_approval`** dihitung saat dibaca: `confirmed_at` berkas lebih baru daripada persetujuan terakhir oleh
  orang (`last_approved_at`, modul approval). Berkas yang masuk setelah data kembali ke draf, termasuk pengganti bernama
  sama, ikut tertandai sampai orang menyetujuinya lagi. Persetujuan otomatis tidak dihitung: belum ada yang menilai.
- **Pratinjau** tidak menambah jalur di server: URL unduh yang sama, tetap `attachment` + tipe opak + `nosniff`. Klien
  membacanya sebagai data dan membuat URL `blob:` dengan tipe dari `content_type` hasil deteksi, hanya untuk PNG, JPEG, GIF,
  WebP, dan PDF. Gambar tampil di dialog (`img-src blob:`); PDF dibuka di tab baru dengan penampil bawaan browser, sehingga
  `frame-src` dan `object-src` tetap tertutup. HTML dan SVG tidak pernah lolos deteksi dan tidak ada di daftar itu.
  **Batas ukuran gambar (#339):** klien membaca lebar dan tinggi dari kepala berkas sebelum menampilkannya: JPEG maks. 200 MP
  (foto ponsel), PNG, GIF, dan WebP maks. 50 MP. Di atas itu, atau bila ukurannya tidak terbaca, hanya unduh yang tersedia.
  Diperiksa di klien karena yang dilindungi tab pengguna itu sendiri; server tidak menyimpan ukurannya. Jumlah frame GIF dan
  WebP bergerak tidak dibatasi.
- Daftar membawa nama pengunggah untuk anggota tenant yang masih ada.

## Addendum (#335): syarat sebelum dokumen keuangan
- **Dokumen terposting:** berkasnya tidak bisa dihapus (422 `record.posted_locked`), juga tanpa `__approval__`. Berlaku untuk model
  dengan `is_posted()` atau `__posted_statuses__`; barisnya ikut dikunci, jadi posting dan penghapusan yang bersamaan saling
  menunggu. Menambah berkas tetap boleh (mis. bukti kirim).
- **Startup gagal** bila sebuah kunci `ParentAccessRegistry` tidak punya tepat satu model dengan `__attachment_parent__` itu. Tanpa itu,
  dokumennya lolos dari catatan penyunting, tanda berkas susulan, larangan hapus, dan purge.
- **Penyetuju diberi tahu:** detail pengajuan memuat `files_deleted`, jumlah berkas yang dihapus sejak persetujuan terakhir oleh orang,
  atau sejak pengajuan pertama bila belum pernah disetujui. Pengajuan yang dibatalkan atau dikembalikan tidak mereset hitungan.
  Hanya jumlah, tanpa nama; tidak butuh izin Log Audit. Berkas yang diunggah lalu dihapus di antaranya ikut terhitung.
- **Diterima:** menghapus berkas tidak menaikkan `version`, jadi pengaju bisa mengajukan data yang berkasnya baru dihapus orang lain.
  Penyetuju tetap menilai isi sebenarnya, dan yang menghapus tidak bisa menyetujuinya.
- Urutan hapus/konfirmasi terhadap ajukan/setujui diuji dengan transaksi yang benar-benar mengantre di dokumen yang sama.

## Addendum (#247): prasyarat adapter storage
- **Tiket yang ditolak `confirm`** (`too_large`, `size_mismatch`, `type_not_allowed`) tetap memesan kuota tenant dan batas per
  pengguna sampai umur URL unggah lewat, sama dengan `pending`: penolakan tidak mencabut URL PUT. Ini menutup celah di addendum
  #229. Berkas `ready` yang dihapus tetap bebas seketika (#319).
- **Sisa `<id>.upload` baris `ready`** (PUT ulang setelah konfirmasi) dihapus GC setelah URL unggahnya mati
  (`ATTACHMENT_UPLOAD_URL_TTL_SECONDS` + 5 menit), lalu baris ditandai `upload_deleted_at` (migrasi `0038`).
- **Baris `rejected` yang sudah bersih** dilewati lewat `objects_deleted_at` (#319). Baris baru berumur < 1 hari belum
  ditandai, jadi di atas kapasitas satu run sisanya menunggu paling lama sampai baris lama ditandai.
- **URL unggah logo** memakai batas laju, kuota tenant, dan batas per pengguna yang sama (`reserve_external_upload`): satu baris
  `pending` per tiket dengan kunci tiruan, dihitung sampai TTL `pending`. Logo yang sudah terpasang tidak dihitung
  (maks. 1 MiB per company).
- **Logo yang diunggah tapi tak dipasang:** baris tiket menyimpan `external_key`, dikosongkan saat PATCH memasangnya. PATCH atas
  tiket yang sudah kedaluwarsa ditolak; GC menghapus objeknya bila tak dirujuk `companies.logo_key`. Selama GC belum dijadwalkan
  (#248) objeknya tetap menumpuk.
- **Sisa:** URL PUT logo masih berlaku sampai 60 detik setelah PATCH, sehingga isi yang sudah diverifikasi bisa ditimpa (maks.
  ukuran tiket; unduhan tetap memaksa tipe gambar + `nosniff`). Menyalin ke kunci final belum dilakukan: `logo_key` yang
  dikirim klien akan berubah.
