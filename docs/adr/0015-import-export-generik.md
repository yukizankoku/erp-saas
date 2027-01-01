# ADR 0015 — Import & export Excel generik

**Status:** Diusulkan · **Kebutuhan:** CORE-IMX-01..07 (PRD §7.0) · **Issue:** #13

## Konteks
Setiap menu perlu impor/ekspor Excel/CSV dengan template, validasi, dan laporan galat yang seragam.
Berkas unggahan adalah input tak tepercaya (zip bomb, formula injection, XXE) dan data ekspor harus
menghormati keamanan level field.

## Keputusan
1. **Library-first** (`app/framework/imx/`): pustaka murni tanpa DB/HTTP/migrasi — `spec` (metadata kolom),
   `export`, `template`, `reader`, `validate`, `importer`. Dependensi: `openpyxl` (MIT);
   tanpa lisensi GPL/AGPL. Galat bertipe `ImxError` (kode stabil `imx.*`, pesan id+en di `errors.py`).
2. **Escape formula:** string yang (setelah spasi awal) diawali `=`, `+`, `-`, `@`, TAB, atau CR diberi awalan `'`.
   CSV: awalan teks; XLSX: sel eksplisit bertipe string (`data_type='s'`) dengan awalan yang sama. Angka
   (termasuk negatif) tetap numerik dan tidak di-escape. Berlaku juga untuk label header dan berkas galat.
   Di CSV, setiap bagian setelah `;`, TAB, atau baris baru juga diberi awalan. Awalannya bisa dibalik persis: teks yang aslinya
   sudah `'` + rumus ikut diberi `'`, dan impor membuang tepat satu dari setiap bagian (#324). Berlaku untuk teks tanpa spasi di
   tepinya; impor memangkas spasi itu.
3. **Batas bawaan pembaca** (`ReaderLimits`, dapat diubah pemanggil): berkas 10 MB (dicek pertama), 200 entri zip,
   100 MB total terurai, rasio kompresi per entri ≤ 100x, 5.000 baris per paket (ditolak dengan `imx.too_many_rows`,
   tidak dipotong diam-diam), 200 kolom, 32.767 karakter per sel. Zip diperiksa dengan `zipfile` SEBELUM
   berkas dibaca; entri terenkripsi/metode kompresi tak didukung ditolak. Rumus tidak pernah dievaluasi. Sejak bagian B2
   berkas dibaca oleh `imx/xlsx.py`, bukan openpyxl (alasannya di bawah).
   CSV: UTF-8 (dengan/tanpa BOM), delimiter `,`/`;` dideteksi dari baris header.
4. **FLS gagal tertutup:** pemanggil memberi himpunan kunci field yang boleh dibaca/ditulis; kolom di luar
   himpunan (termasuk kunci tak dikenal, atau himpunan kosong) dibuang. Pada impor, header kolom terlarang
   diabaikan. Bila kolom kunci pencocok terbuang, `import_keys` dikosongkan (hanya create).
5. **Dry-run** memakai jalan yang sama dengan eksekusi, lalu di-ROLLBACK (diubah di bagian B2; semula hanya validasi).
   Mode `all_or_nothing` tidak menyimpan apa pun bila ada satu galat; `skip_errors` menyimpan baris yang berhasil saja.
6. Nomor baris pada galat = nomor baris spreadsheet (header = 1). Kunci duplikat dalam satu berkas dilaporkan
   sebagai galat baris. Referensi (`ref`) diselesaikan lewat resolver pemanggil; tak ditemukan/ambigu = galat.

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

Tombol Ekspor di `ListView` mengirim filter, urutan, dan kolom yang tampil. Tenant arsip mengunduh dari bagian "Unduh
data" di halaman paket (#274): `GET /meta/exports` (semua anggota, `allow_when_archived`) memberi daftar sumber daya yang
boleh diekspor pemanggil. Flag `archived` di responsnya terlihat oleh semua anggota (diterima). Modul diperiksa tanpa
company (`strict_unscoped`, fail-closed): modul yang dimatikan di salah satu company tidak ditawarkan; jangan
dilonggarkan. Belum ada: ekspor besar lewat job (CORE-IMX-08).

## Bagian B2: impor daftar (CORE-IMX-03..07)
`GET <list>/import/template` dan `POST <list>/import` (`framework/list_import.py`), pertama untuk company, cabang, gudang
(`modules/org/imports.py`). Modul lain cukup menulis `ImportAdapter`: pencarian rujukan/record lama, `create`, `update`.
- **Tanpa simpanan:** klien mengirim berkas yang sama (body mentah, maks. 4 MB karena batas body serverless; tanpa dependensi
  multipart) untuk tiap langkah: `dry_run=true` (bawaan) lalu `dry_run=false`. Tidak ada berkas pelanggan yang tersimpan.
- **Simulasi = eksekusi + ROLLBACK:** setiap baris ditulis lewat service modul di savepoint-nya sendiri, jadi kode bentrok,
  kuota, scope, dan aturan field kustom ditemukan sejak simulasi. Data bisa berubah di antara simulasi dan eksekusi: eksekusi
  selalu memeriksa ulang dan mengembalikan laporan yang sama bentuknya.
- **Izin:** rute butuh `import`, ditambah `view` (laporan memberi tahu apakah data sudah ada), lalu `create`/`edit` per baris.
  Migrasi `0022` memberi izin `org.*.import` ke role Admin tenant lama (Keputusan PO 10, ADR 0020).
- **Kolom** = field metadata yang boleh ditulis + field kustom yang boleh diubah role pemanggil (kecuali relasi dan file).
  Judul dicocokkan dengan label id/en atau kunci (label field kustom tidak bisa mengalahkan kolom lain); `map=<nomor kolom>:<kunci>` menggantikannya. Kolom terlarang dan tak dikenal
  dijawab identik.
- **Tambah atau perbarui:** company menurut kode; cabang/gudang menurut perusahaan + kode. Sel kosong = nilai lama tetap (jadi
  impor tidak bisa mengosongkan field). Kolom kunci tidak bisa diubah lewat impor.
- **Rujukan** dicocokkan lewat kode, lalu nama persis, hanya di antara data dalam scope (dan company aktif). Seperti label
  `reference` (ADR 0019 §3), ini tidak menuntut izin `view` model yang dirujuk.
- **Galat** per baris: nomor baris, kolom, kode, pesan id/en. JSON memuat 200 pertama; `result=error_file` memberi xlsx lengkap.
- **Batas:** `min(import_max_rows paket, 10.000)` baris, 100 kolom, 30 MB terurai, 10 detik
  menerima body, 20.000 galat, 20 permintaan per menit per pengguna, dan slot
  berkas yang sama dengan ekspor. Impor dihentikan tanpa menyimpan apa pun setelah 18 detik (fungsi serverless 30 detik) atau
  200 baris gagal disimpan. Terukur di lokal ±4-5 ms per baris; berkas yang lebih besar menunggu job (CORE-IMX-08).
- **Selama impor berjalan** kunci kuota paket (`ensure_capacity`) dipegang sampai transaksi selesai: penambahan data sejenis di
  tenant yang sama menunggu 3 detik lalu dijawab 409. Mengubah baris yang sedang diimpor ikut menunggu, paling lama 18 detik.
  Sebaliknya impor menunggu baris yang dikunci orang lain paling lama 3 detik (`lock_timeout`), lalu 409.
- **Berkas berbahaya (`imx/xlsx.py`):** berkas dari luar tidak pernah diberikan ke openpyxl, yang hanya dipakai menulis. openpyxl membuat
  objek untuk semua isi paket dan mengikuti relasi bersarang: 0,2 MB → 1 GB, atau berjam-jam, walau ukuran dan rasio zip dibatasi.
  Pembaca sendiri membuka paling banyak enam bagian (dua relasi, workbook, gaya, teks bersama, satu lembar), masing-masing sekali,
  sebagai aliran expat tanpa pohon. Batasnya: 2,5 juta elemen per berkas, 256 KB per tag, 1.000 nama berbeda, 50 tingkat; DOCTYPE
  ditolak. Terukur untuk berkas buatan: paling lama ±4 detik dan ±115 MB. `defusedxml` dilepas karena openpyxl tidak lagi membaca.
- **Nilai Excel:** hasil baca diuji sama dengan openpyxl, kecuali yang di openpyxl salah diam-diam: angka dibulatkan ke 15 digit seperti
  tampilan Excel (`1001.0` → 1001), lembar tersembunyi dilewati, dan rumus tanpa hasil tersimpan menjadi galat baris (`formula`),
  bukan sel kosong. Format tampilan seperti `0000` tidak diikuti: kolom teks di template sudah berformat teks.
- **Audit:** perubahan baris bersumber `import`, ditambah satu event `import` (jumlah, mode, kolom; tanpa nilai). Simulasi tidak
  diaudit; jumlah barisnya masuk log aplikasi.

Belum ada: impor besar lewat job (CORE-IMX-08), memperbarui menurut external ID, impor relasi field kustom.

## Alternatif
Pandas (ditolak: berat, evaluasi tipe implisit); menulis `'` hanya untuk CSV (ditolak: XLSX tetap bisa
menafsirkan string sebagai rumus bila tipe sel tidak eksplisit); memotong baris berlebih (ditolak: kehilangan
data diam-diam).

**Penguatan (security round 1):** `exists` pada `validate_rows` wajib terscope tenant dan terbatas pada record yang boleh dibaca user (kalau tidak, create-vs-update menjadi oracle keberadaan); angka dibatasi (≤ 38 digit, eksponen ≤ 18); `allowed` wajib eksplisit (`ALL_COLUMNS` bila memang semua) pada ekspor dan pemetaan header; escape memakai NFKC + whitespace unicode + `|`.
