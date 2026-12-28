# ADR 0015 — Import & export Excel generik (bagian A: pustaka)

**Status:** Diusulkan · **Kebutuhan:** CORE-IMX-01..07 (PRD §7.0) · **Issue:** #13

## Konteks
Setiap menu perlu impor/ekspor Excel/CSV dengan template, validasi, dan laporan galat yang seragam.
Berkas unggahan adalah input tak tepercaya (zip bomb, formula injection, XXE) dan data ekspor harus
menghormati keamanan level field.

## Keputusan
1. **Library-first** (`app/framework/imx/`): pustaka murni tanpa DB/HTTP/migrasi — `spec` (metadata kolom),
   `export`, `template`, `reader`, `validate`, `importer`. Dependensi: `openpyxl` (MIT) dan `defusedxml` (PSF);
   tanpa lisensi GPL/AGPL. Galat bertipe `ImxError` (kode stabil `imx.*`, pesan id+en di `errors.py`).
2. **Escape formula:** string yang (setelah spasi awal) diawali `=`, `+`, `-`, `@`, TAB, atau CR diberi awalan `'`.
   CSV: awalan teks; XLSX: sel eksplisit bertipe string (`data_type='s'`) dengan awalan yang sama. Angka
   (termasuk negatif) tetap numerik dan tidak di-escape. Berlaku juga untuk label header dan berkas galat.
3. **Batas bawaan pembaca** (`ReaderLimits`, dapat diubah pemanggil): berkas 10 MB (dicek pertama), 200 entri zip,
   100 MB total terurai, rasio kompresi per entri ≤ 100x, 5.000 baris per paket (ditolak dengan `imx.too_many_rows`,
   tidak dipotong diam-diam), 200 kolom, 32.767 karakter per sel. Zip diperiksa dengan `zipfile` SEBELUM
   openpyxl memuat; entri terenkripsi/metode kompresi tak didukung ditolak. Muat `read_only=True, data_only=True`
   — rumus tidak pernah dievaluasi. `defusedxml` terpasang sehingga openpyxl memakainya untuk parsing XML.
   CSV: UTF-8 (dengan/tanpa BOM), delimiter `,`/`;` dideteksi dari baris header.
4. **FLS gagal tertutup:** pemanggil memberi himpunan kunci field yang boleh dibaca/ditulis; kolom di luar
   himpunan (termasuk kunci tak dikenal, atau himpunan kosong) dibuang. Pada impor, header kolom terlarang
   diabaikan. Bila kolom kunci pencocok terbuang, `import_keys` dikosongkan (hanya create).
5. **Dry-run:** `run_import(dry_run=True)` memvalidasi dan menghitung (akan dibuat/diperbarui) tanpa pernah memanggil
   `apply`. Mode `all_or_nothing` tidak menerapkan apa pun bila ada satu galat; `skip_errors` menerapkan baris valid
   saja. Transaksi/savepoint DB adalah tanggung jawab pemanggil (rollback bila `apply` melempar).
6. Nomor baris pada galat = nomor baris spreadsheet (header = 1). Kunci duplikat dalam satu berkas dilaporkan
   sebagai galat baris. Referensi (`ref`) diselesaikan lewat resolver pemanggil; tak ditemukan/ambigu = galat.

## Ditunda (bagian B, impor)
Rute HTTP (unduh template, unggah, dry-run, unduh galat) dengan permission & `require_module`; antrean job impor
besar (`JobQueue`) beserta tabel job/riwayat; unggah via lampiran (`ObjectStorage`) dan pemindaian; integrasi
dynamic fields (menunggu #82); spesifikasi isolasi tenant untuk endpoint baru; pencatatan audit per paket impor.

## Bagian B1: ekspor tampilan daftar (CORE-IMX-01)
`GET <list>/export?format=xlsx|csv&columns=...` (`framework/list_export.py`), pertama untuk company, cabang, gudang.
- **Baris** lewat service daftar yang sama (scope, RLS, filter, `q`, `sort`, `company_id`, `branch_id`); `page`,
  `page_size`, `group_by` diabaikan.
  Butuh izin `export` **dan** `view`.
- **Kolom** = field metadata yang terbaca pemanggil + `cf.<key>` yang terlihat oleh role-nya; kosong = kolom default
  daftar. Kolom redaksi (`exportable: false`, mis. NPWP) tidak masuk berkas. Kolom terlarang, tersembunyi, atau tak dikenal dijawab identik (422 `list.field_not_allowed`).
- **Isi:** referensi memakai nama target (aturan label ADR 0019), waktu memakai teks ISO UTC, angka field kustom memakai
  sel angka, relasi field kustom masih berupa UUID. Pemegang `org.branch.view` + `export` tanpa `org.company.view` jadi
  melihat nama badan hukum induknya; diterima, sama dengan aturan label `reference` ADR 0019 §3.
- **Field kustom** memakai definisi company aktif atau `company_id`. Tanpa keduanya, field yang hanya terlihat lewat definisi
  company tidak bisa diminta (422), walau tampil di daftar lintas company.
- **Escape:** karakter kontrol yang tidak sah di XML dibuang. Khusus CSV, bagian setelah `;`, tab, dan baris baru di dalam
  nilai ikut di-escape: Excel ber-locale Indonesia memisah sel dengan `;`.
- **Paket:** rute ekspor bertanda `allow_when_archived` (ADR 0020 §6).
- **Batas** 10.000 baris dan 300.000 sel (lebih dari 30 kolom → baris lebih sedikit): lebih dari itu 422
  `export.too_many_rows`, tidak dipotong.
- **Beban (#273):** seluruh ekspor berjalan di dalam `export_slot`: satu ekspor per pengguna, 2 per tenant, 3 per proses (429
  `export.busy`), dan 10 per menit per pengguna (429 `export.rate_limited`: percobaan di memori proses, termasuk yang
  ditolak, ditambah berkas selesai dari event audit untuk lintas instance). Penuh = ditolak, tidak diantrekan, karena
  permintaan yang menunggu memegang koneksi DB. Transaksi baca ditutup sebelum berkas ditulis (di thread), lalu event audit
  memakai transaksi baru. Batas bersamaan tidak berlaku lintas instance. Ukuran byte belum dibatasi: teks panjang (sampai
  4.000 karakter per sel) bisa membuat berkas besar walau jumlah selnya di bawah batas → diselesaikan bersama ekspor job.
- **Audit:** satu event `export` per berkas (format, jumlah baris, kolom, nama field filter; tanpa nilai filter).
- Judul kolom id/en di `FIELD_LABELS` per modul, disamakan dengan `packages/i18n` oleh test.

Tombol Ekspor di `ListView` mengirim filter, urutan, dan kolom yang tampil. Belum ada: ekspor besar lewat job (CORE-IMX-08)
dan layar unduh untuk tenant arsip (#274).

## Alternatif
Pandas (ditolak: berat, evaluasi tipe implisit); menulis `'` hanya untuk CSV (ditolak: XLSX tetap bisa
menafsirkan string sebagai rumus bila tipe sel tidak eksplisit); memotong baris berlebih (ditolak: kehilangan
data diam-diam).

**Penguatan (security round 1):** `exists` pada `validate_rows` wajib terscope tenant dan terbatas pada record yang boleh dibaca user (kalau tidak, create-vs-update menjadi oracle keberadaan); angka dibatasi (≤ 38 digit, eksponen ≤ 18); `allowed` wajib eksplisit (`ALL_COLUMNS` bila memang semua) pada ekspor dan pemetaan header; escape memakai NFKC + whitespace unicode + `|`.
