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

## Ditunda (bagian B)
Rute HTTP (unduh template, unggah, dry-run, unduh galat) dengan permission & `require_module`; antrean job impor
besar (`JobQueue`) beserta tabel job/riwayat; unggah via lampiran (`ObjectStorage`) dan pemindaian; integrasi
dynamic fields (menunggu #82); spesifikasi isolasi tenant untuk endpoint baru; pencatatan audit per paket impor.

## Alternatif
Pandas (ditolak: berat, evaluasi tipe implisit); menulis `'` hanya untuk CSV (ditolak: XLSX tetap bisa
menafsirkan string sebagai rumus bila tipe sel tidak eksplisit); memotong baris berlebih (ditolak: kehilangan
data diam-diam).

**Penguatan (security round 1):** `exists` pada `validate_rows` wajib terscope tenant dan terbatas pada record yang boleh dibaca user (kalau tidak, create-vs-update menjadi oracle keberadaan); angka dibatasi (≤ 38 digit, eksponen ≤ 18); `allowed` wajib eksplisit (`ALL_COLUMNS` bila memang semua) pada ekspor dan pemetaan header; escape memakai NFKC + whitespace unicode + `|`.
