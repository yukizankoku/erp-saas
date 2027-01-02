# ADR 0024: Dokumen dengan baris

- Status: Diusulkan
- Issue: #427 [CORE-UX-02]
- Rujukan: ADR 0021 §3, §8, §10; ADR 0023 §4-5

## Konteks
Penawaran, pesanan, penerimaan, tagihan, dan jurnal punya baris (ADR 0023 §5). ADR 0021 §10 sudah menjaga baris terhadap status
dokumennya, tetapi belum ada cara menyimpan dokumen beserta barisnya sekaligus. Menyimpan baris satu per satu menaikkan versi
dokumen berkali-kali dan bisa meninggalkan dokumen setengah tersimpan.

## Keputusan

### 1. Model, skema, dan pembaruan
Framework (PR-1) dan generator (PR-2) sudah berjalan.

**YAML** (satu set baris per dokumen; kuncinya selalu `lines`):
```yaml
- name: order
  plural: orders
  title: code                # baru: boleh `code` bila ada `lines` (pesanan tidak punya nama)
  approval: {amount: total}
  fields:
    - {name: total, type: money, computed: true, label: {id: Total, en: Total}}
  lines:
    label: {id: Baris pesanan, en: Order lines}
    min: 1                   # diperiksa saat diajukan atau diposting, bukan saat menyimpan draft
    max: 500                 # bawaan dan batas atas
    totals: [amount]         # kolom yang dijumlahkan di kaki tabel web
    fields:
      - {name: product_id, type: ref, ref: products.product, required: true, label: {id: Produk, en: Product}}
      - {name: quantity, type: quantity, above: 0, required: true, label: {id: Jumlah, en: Quantity}}
      - {name: amount, type: money, computed: true, label: {id: Nilai, en: Amount}}
```
- `computed: true` (baru, hanya angka, hanya pada sumber daya ber-`lines`): ada di skema baca, tidak ada di skema tulis, `NOT NULL DEFAULT 0`, diisi kait server. Pada dokumen berbaris, field `approval.amount` WAJIB `computed`. Tanpa itu klien bisa mengirim total kecil untuk menghindari syarat persetujuan. Startup sudah menolak nominal persetujuan yang ada di schema tulis (PR-1).
- Generator menolak: `lines` tanpa `approval` (penjaga §10 hanya mengenali dokumen ber-`__approval__` atau yang bisa terposting), `lines` bersama `parent`, `long_text`/`unique` di baris, ref baris ke data per cabang/gudang bila kepala dokumennya tidak punya dimensi itu, dan jumlah `max` teks × `max` baris > 500.000 karakter. `lines` menjadi nama field terlarang (`demo.yaml` memakainya sebagai integer: ganti nama).
- **Hasil generate:** kelas `OrderLine`, tabel `<modul>_order_lines` (maks. 40 karakter), kolom `company_id`, `order_id`, `position`, dan field baris. FK komposit `(tenant_id, company_id, order_id)`, indeks `(tenant_id, order_id, position)` tidak unik (menukar urutan akan melanggar indeks unik). `OrderLine` tidak didaftarkan sebagai sumber daya: tanpa rute, izin, `__ui__`, `code`, atau lampiran sendiri. Induk: `__recycle_children__`.
- **Pemeriksaan runtime** (juga untuk model tulisan tangan). `check_documents()` menolak deklarasi `lines` bila barisnya tidak ada di `__recycle_children__`, dokumennya tidak ber-`__approval__` atau tidak bisa terposting, tanpa kolom `position`, urutan kelasnya sebelum dokumennya, ber-`__plan_quota__`, punya anak sendiri, schema inputnya bukan `id` + kolom bisnis baris, atau `min`/`max` di luar 0-500. `register()` menolak kolom tenant FK baris yang bisa ditulis tanpa `FieldUI(ref=...)`, dan `check()` menolak rujukan baris ke data per cabang/gudang bila dokumennya tidak punya dimensi itu.
- **Deklarasi** di `ModelUI(lines=LinesUI(table, input_schema, read_schema, fields, min, max, totals, balanced))`. Dipakai service, metadata web, `check_references`, dan `used_by`. Jurnal tulisan tangan memakai deklarasi yang sama.
- **Skema:** `OrderCreate.lines: list[OrderLineIn] = []`, `OrderUpdate.lines: list[OrderLineIn] | None` (tidak dikirim = tidak berubah, `null` = 422), keduanya `max_length=max`. `OrderLineIn(CleanInput)` = `id: UUID | None` + field. `OrderDetail(OrderRead)` menambah `lines: list[OrderLineRead]` dan menjadi jawaban GET satu, POST, PATCH, dan submit. Daftar tetap `OrderRead` tanpa baris.
- `<ref>_label` pada baris berbentuk `kode — nama`, sama dengan pilihan di `ApiLookup`. Satu query per kolom ref.

**Aturan PATCH:** `lines` = keadaan akhir lengkap, `If-Match` = versi dokumen. Baris tidak punya versi di API.
1. `id` milik dokumen ini dan aktif: diperbarui, hanya kolom yang berbeda. Tanpa `id`: baris baru (UUIDv7 dari server). Baris lama yang tidak disebut: soft delete dengan batch sendiri.
2. `id` asing, terhapus, milik dokumen lain, atau dikirim saat POST: 422 dengan galat baris `record.line_unknown`. `id` kembar: `record.line_duplicate`. Tidak pernah diam-diam dibuat baru.
3. Urutan = urutan array. `position` hanya perlu naik: jalan dari atas, bila `position <= sebelumnya` isi `sebelumnya + 1`. Menghapus atau menambah di akhir tidak menyentuh baris lain; menyisipkan di tengah menggeser yang di bawahnya. Nomor baris di layar dihitung dari indeks. Baca: `ORDER BY position, id`.

**Alur di service.** `framework/document_lines.py` berisi kelas `DocumentLines` yang berdiri sendiri. `ResourceService` memakainya, dan service jurnal bisa memakainya langsung (Journal tidak punya `code`, jadi belum bisa didaftarkan sebagai sumber daya): `load` → `draft` → `check_references` → isi kolom `computed` → `writer` sebagai `attach`. Baris untuk jawaban detail dibaca `read`; `read_records` memanggilnya bila schema detail punya `lines` (bawaan `[]`). `min` diperiksa `prepare_submit` (`record.lines_min`).
- Urutan: terlihat → scope tulis → versi → field kustom → muat baris lama (1 query) → cocokkan id → rujukan kepala lalu baris → kait `prepare_lines(values, lines, record)` → `validate` → nomor seri (create) → simpan.
- `prepare_lines` menerima keadaan akhir semua baris, juga saat PATCH hanya mengubah kepala (mis. diskon), lalu mengisi kolom `computed`. Kait tidak boleh menambah, membuang, atau mengurutkan baris, atau mengubah `id` dan kolom ber-`FieldUI(ref=...)` (baris maupun kepala), karena rujukan sudah diperiksa sebelumnya; pelanggaran = galat program (`ValueError`).
- Angka dibulatkan ke skala kolomnya (setengah menjauhi nol, seperti PostgreSQL) sebelum dibandingkan dan disimpan, jadi hasil seperti qty/3 tidak tampak berubah di setiap penyimpanan.
- Rujukan baris diperiksa per kolom dengan satu `SELECT ... WHERE id IN (...) ORDER BY id FOR KEY SHARE`, dan hanya untuk nilai baru atau berubah.
- **Satu flush, satu kenaikan versi.** `TenantRepository.create/update` mendapat argumen `attach: Callable[[T], None]`, dipanggil di dalam savepoint yang sudah ada, tepat sebelum flush. Saat create, `id` dokumen diisi lebih dulu supaya penjaga §10 mengenalinya sebagai dokumen baru. Kalau baris dikirim dalam flush kedua, versi naik lagi dan dokumennya dikunci ulang.
- Hanya baris yang berubah: kepala tetap naik satu versi lewat penjaga §10. Tidak ada yang berubah: versi tetap.
- Tanpa `relationship()`, SQLAlchemy mengurutkan INSERT menurut `modul.NamaKelas`, bukan menurut FK. `OrderLine` selalu sesudah `Order`. `check_documents()` harus menolak model baris yang urutannya sebelum dokumennya.

**Terukur saat perancangan** (PostgreSQL lokal, model uji `Bill`/`BillLine` tanpa ref dan tanpa RLS, termasuk audit):

| Operasi | 200 baris | 500 baris | Perintah SQL |
|---|---|---|---|
| Buat dokumen + baris | 38-80 ms | 108-168 ms | 4 |
| Ubah 1 baris + tambah 1 | 9 ms | 6 ms | 6 |
| Ubah semua baris | 81 ms | 270 ms | satu UPDATE per baris + 8 |

UPDATE per baris tidak bisa digabung selama `BaseRecord` memakai `version_id_col`, dan UPDATE massal ditolak penjaga §10. Itu hanya terjadi bila semua baris berubah. Pada latensi database 1 ms tambahannya kira-kira 0,2 detik untuk 200 baris, masih di bawah anggaran tulis 800 ms. Jadi tidak ada jalur khusus.

### 2. Perilaku lintas fitur
- **Audit:** tetap satu entri per baris yang berubah, ditulis dalam satu INSERT. Riwayat dokumen saat ini hanya menampilkan kepala, jadi PR-6 menambahkan entri baris dengan mencari id baris lewat FK (tanpa migrasi audit, filter company tetap).
- **Batas:** 500 baris. Batas body tetap 1 MiB; 500 baris biasa sekitar 150 KB, dan kasus terburuk dijaga aturan 500.000 karakter di generator.
- **Kuota:** baris tidak dihitung. Model baris ber-`__plan_quota__` ditolak saat startup.
- **Data pribadi:** `personal` tetap wajib dinyatakan di field teks dan masuk `__audit_personal__`. Nilainya tidak masuk draf browser.
- **Field kustom pada baris:** ditunda. Kolomnya ada dari `BaseRecord`, tetapi input menolaknya.
- **Recycle:** baris ikut hapus dan pulih bersama dokumennya. Baris yang dihapus sendiri tidak ikut pulih. Model baris hasil generate memakai `__recyclable__ = True` tanpa `__recycle_permissions__`: tidak tampil di Recycle Bin, tetapi dibersihkan job retensi. Jurnal tidak, karena role aplikasi tanpa DELETE. Memulihkan dokumen masih beberapa query per baris (angka di §6).
- **Persetujuan:** `approved` yang barisnya berubah kembali ke `draft` (`reopen_on_change`), pengubahnya masuk `approval_editors`. `pending` = 409, terposting = 422. Semua sudah dijaga §10.
- **Hapus rujukan:** `used_by` ikut memeriksa `LinesUI.fields` semua sumber daya terdaftar dan melaporkan jenis dokumennya. Tanpa ini produk yang dipakai baris pesanan bisa dihapus. Dokumen yang tidak terdaftar sebagai sumber daya tidak ikut diperiksa; akun yang dipakai baris jurnal (termasuk draft) dijaga `AccountService`.
- **Ekspor:** kepala saja dulu. **Impor:** rute dan izin `import` tidak dibuat untuk dokumen berbaris; tempel dari Excel menutup kebutuhan awal. Keduanya perlu issue lanjutan (lihat Hal yang ditunda).

### 3. Galat per baris
Bentuk `loc`-nya sama dengan galat Pydantic, jadi web cukup satu pembaca. Kode jawaban selalu `record.field_invalid`; sebabnya ada di `errors[].code`. Tidak memakai `details`:
```json
{"status": 422, "code": "record.field_invalid", "errors": [
  {"loc": ["body", "lines", "149", "account_id"], "code": "record.reference_invalid", "msg": "..."},
  {"loc": ["body", "lines", "3"], "code": "accounting.amount_invalid", "msg": "..."},
  {"loc": ["body", "lines"], "code": "accounting.unbalanced", "msg": "..."}]}
```
- Indeks = posisi di array yang dikirim, berupa teks. Tiga tingkat: sel, baris, seluruh tabel. Kelas `RecordLinesInvalid(issues)` mengumpulkan paling banyak 50 galat, sama dengan `MAX_VALIDATION_ERRORS`. Pesan tidak memuat nilai.
- Rujukan tak ada, terhapus, dan di luar scope tetap satu kode yang sama. Indeks hanya menunjuk baris kiriman klien sendiri, jadi tidak membocorkan hal baru.
- Web menyimpan peta indeks terkirim → kunci baris, karena baris kosong tidak dikirim.

### 4. Web (PR-4 dan PR-5)
- **Metadata:** `ModelMeta.lines = {fields, min, max, totals, balanced}`, dibaca `parseModelMeta`. `FormView` memuat `LinesEditor` dengan `lazy()` hanya bila ada. Tanpa dependensi baru; target chunk ≤ 15 KB gzip (batas 100 KB).
- **200 baris:** tabel biasa tanpa virtualisasi, supaya pembaca layar dan Ctrl+F tetap bekerja. Sel tampil sebagai teks; hanya sel aktif yang menjadi input (`ApiLookup` di semua sel berarti ribuan hook). Baris di-`memo`, isian sel disimpan lokal lalu dikirim ke form saat selesai, jadi mengetik tidak merender ulang form.
- **Keyboard** (`role="grid"`, satu tab stop): panah, Home/End, dan PageUp/PageDown berpindah sel; Enter, F2, atau mengetik mulai mengubah; Tab menyimpan lalu ke sel berikutnya, dan di sel terakhir menambah baris; Esc keluar dari mode ubah. Di mode pindah, Tab keluar dari tabel (tidak ada jebakan fokus). Tambah, hapus, dan geser baris punya tombol berlabel. Jumlah baris, hasil tempel, dan galat diumumkan lewat `role="status"`. Sel salah memakai `aria-invalid` dan `aria-describedby`; gagal simpan memindahkan fokus ke sel salah pertama.
- **Tempel:** TSV dari Excel (termasuk sel berkutip berisi tab atau baris baru) diisi mulai sel aktif ke kanan dan bawah, menambah baris bila perlu. Melebihi `max` = seluruh tempelan ditolak. Ada tombol urungkan.
- **Format angka:** buang spasi, NBSP, `Rp`/`IDR`; kurung atau minus di belakang = negatif. Ada titik dan koma: yang terakhir adalah desimal. Satu jenis pemisah yang berulang = ribuan. Satu pemisah diikuti tepat 3 digit (`1.500`) ambigu: ikuti bukti dari angka lain dalam tempelan yang sama, kalau tidak ada ikuti bahasa pengguna. Pesan hasil tempel menyebut format yang dipakai dan menyediakan tombol untuk membalik tafsirnya. Bukti yang bertentangan = sel ditandai, tidak ditebak.
- **Rujukan saat tempel:** cocokkan kode persis lewat `filter[code][in]` per 50 nilai. Generator perlu memasukkan `code` ke `filterable` (indeksnya sudah ada). Yang tidak ketemu tetap tampil sebagai teks bertanda galat.
- **Total:** `decimal.ts` memakai `BigInt` berskala (jumlah dan banding, tanpa `Number`). `balanced: true` menampilkan selisih debit dan kredit. Kolom `computed` pada baris yang baru diubah tampil "dihitung saat disimpan"; rumus pratinjau menyusul bersama modul penjualan.
- **Konflik 409:** gabungkan per `id`: mulai dari baris server, terapkan ubahan, tambahan, dan hapusan lokal. Mengirim ulang array lokal apa adanya akan menghapus baris yang baru ditambah orang lain.
- **Draf (CORE-UX-03):** baris ikut `sessionStorage`, kecuali kolom pribadi.

### 5. Tahapan
| PR | Lingkup | Keadaan |
|---|---|---|
| 1. Framework | `framework/document_lines.py`, jalur simpan `ResourceService`/`TenantRepository`, `used_by`, label, `LinesUI`, `check_documents` | selesai |
| 2. Generator | `new_module.py`, `demo.yaml`, JSON meta, isolasi; `approval.amount` wajib `computed`; pulih dan purge 200 baris | selesai |
| 3. Jurnal manual | `modules/accounting`: `LinesUI`, draft dan posting, izin | selesai (§7) |
| 4. Web: logika murni | angka, tempel dari Excel, penggabungan baris, peta galat | belum |
| 5. Web: `LinesEditor` | komponen isian baris, keyboard, aksesibilitas | belum |
| 6. Riwayat dan draf | riwayat baris di `HistoryPanel`, draf `sessionStorage` | belum |

### 6. Catatan pelaksanaan PR-2
- **Angka terlalu besar.** Input sudah aman sejak sebelumnya: generator memasang `max_digits` dan `decimal_places` (kepala dan baris), dan Pydantic membatasi digit bulatnya. Modul yang sudah dirilis tidak perlu diubah. Hasil hitungan kait server diperiksa framework sebelum disimpan: 422 `record.number_too_large` di `body.lines.<i>.<kolom>` atau `body.<field>`.
- **Impor.** Dokumen berbaris tidak mendapat rute maupun izin impor, jadi pemetaan galat baris ke baris berkas belum diperlukan. Dikerjakan bersama impor dokumen (Hal yang ditunda).
- **Tambahan di luar rancangan awal:**
  - `computed` menolak `required`, `min`, `above`, dan `example`: kolomnya bermula 0.
  - Nama field baris `position` dan `<dokumen>_id` terlarang; nama sumber daya `<dokumen>_line` ditolak.
  - Batas 500.000 karakter hanya menghitung field `text`.
  - Ref baris ke `org.branch`/`org.warehouse` juga mensyaratkan dimensi itu di kepala, sama dengan `check()`.
  - Model baris memakai `__document_links__` untuk kolom rujukannya, supaya boleh menunjuk dokumen lain.
  - `ModelMeta.lines` juga memuat `labelKey` (`field.<key>.lines`). Field barisnya memakai kunci `field.<key>.lines.<nama>`.
- **Kolom `computed` dijaga saat runtime** (hasil review keamanan). Framework mengenalnya dari deklarasi `ModelUI.computed` dan `LinesUI.computed`, bukan menebak:
  - Nilai lamanya dikosongkan sebelum `prepare_lines`; kolom yang belum terisi sesudahnya = `ValueError` yang menyebut kolomnya, dan tidak ada yang tersimpan. Hasil hitungan yang sama tidak menaikkan versi.
  - Startup menolak: service tanpa override `prepare_lines`, `computed` tanpa `lines` (generator juga menolak), kolom `computed` di schema tulis, dan nominal persetujuan dokumen berbaris yang tidak dideklarasikan `computed`.
  - Kerangka service hasil generate berisi `prepare_lines` yang melempar `NotImplementedError` sampai diisi.
  - Jaminan "terisi" tidak membuktikan rumusnya benar; itu tetap diperiksa di review modul.
- **Izin per field pada baris** (`read_perm`/`write_perm`) ditolak saat startup: hanya metadata yang menyaringnya, bukan API.
- **Angka hasil kait:** `int` dan `Decimal` diperiksa terhadap presisi kolom; `float` adalah galat program.
- **Uji perilaku** atas modul hasil generate ada di `scripts/module_specs/demo_lines_test.py`, dijalankan `check_generator.sh`.

**Terukur, 200 baris** (lewat HTTP, PostgreSQL lokal dengan RLS dan audit, modul `demo`):

| Operasi | Waktu | Perintah SQL |
|---|---|---|
| Buat | 0,37 detik | 20 |
| Hapus (ke Recycle Bin) | 0,16 detik | 214 |
| Pulihkan | 0,76 detik | 1017 |
| Purge | 0,69 detik | 618 |

Pulih dan purge kira-kira 5 dan 3 perintah per baris, jadi pada 500 baris sekitar 2 detik, di atas anggaran tulis 800 ms. Keduanya jarang dipakai; dioptimalkan bila keluhan muncul.

### 7. Catatan pelaksanaan PR-3 (jurnal manual)
- **Rute** di bawah `/accounting`: `journals` (daftar, detail berbaris, buat, ubah, hapus, `post`, `reverse`) dan `account-roles`. Daftar memakai grammar list standar. `ubah`, `hapus`, dan `post` wajib `If-Match`; `reverse` tidak, karena jurnal terposting tidak berubah.
- **Izin** memakai aksi yang sudah ada, seperti periode: `accounting.journal.view/create/edit/delete`, `approve` = memposting, `configure` = membalik; `accounting.account_role.view/configure`. Diberikan ke role Admin oleh migrasi 0041; role bawaan lain menunggu #441. Halaman dideklarasikan `menu: false` (opsi baru `pages` di `module.yaml`) sampai halaman webnya ada.
- **Akses.** Jurnal tidak menyimpan cabang, jadi melihat maupun mengubahnya butuh akses ke seluruh perusahaan. Pengguna satu cabang: daftar kosong, rute lain 403.
- **Bukan sumber daya terdaftar** (tanpa `code`): `Journal` tetap punya `__ui__` + `LinesUI` (`balanced`, total debit dan kredit), jadi metadata `GET /meta/models/accounting.journal` dan grammar list bekerja tanpa jalur khusus. Yang tidak ikut: ekspor, impor, field kustom, lampiran, Recycle Bin.
- **Draft** boleh tidak seimbang dan kurang dari dua baris, tetapi tiap baris tetap tepat satu sisi lebih dari nol (constraint tabel 0040), dan akun baru atau berganti harus bisa diposting. Saat diposting semua baris diperiksa ulang.
- **Jurnal dari modul lain** hanya bisa dibaca. Membalik di sini ditolak (`accounting.journal_has_source`): ADR 0023 §4 tidak mengizinkannya, dan dokumen asalnya akan tertinggal tanpa pasangan.
- **Seri nomor** tidak dibuat otomatis. Tanpa seri aktif, memposting menjawab 422 `accounting.series_missing`; `accounting.journal` ditawarkan di `GET /numbering/doc-types` (`register_numbered_document`).
- **Urutan kunci** draft: baris jurnal → `accounts` (berbagi), sama dengan memposting (jurnal → periode → `accounts`), jadi edit dan posting bersamaan tidak deadlock.
- Riwayat baris (PR-6) dan halaman web (PR-4, PR-5) belum ada.

## Konsekuensi
- Jalur simpan semua modul berubah: `TenantRepository.create/update` punya argumen `attach` opsional, tanpa efek bila kosong.
  Perubahan lapisan ini wajib menjalankan suite penuh dan review keamanan.
- Dua orang yang mengubah dokumen yang sama: yang kedua selalu mendapat 409, walau barisnya berbeda.
- Form kepala memakai pembaca angka yang sama dengan tabel baris (`web/src/records/decimal.ts`, #458): `1.500` dibaca 1.500 untuk
  bahasa Indonesia, dan isian menampilkan hasil bacaannya sebelum disimpan. Nilai dari API tetap desimal bertitik, tidak ditafsir ulang.
- Model keamanan tidak berubah: tidak ada izin, aturan RLS, atau alur persetujuan baru di PR-1 dan PR-2.

## Hal yang ditunda
- Impor dokumen dan ekspor barisnya. PRD §7 menjanjikan impor dan ekspor di setiap menu (CORE-IMX, P1): buat issue lanjutan, dan
  minta keputusan PO (`needs-po`) bila akan dirilis tanpa itu.
- Field kustom pada baris.
- Rumus pratinjau kolom `computed` di web (bersama modul penjualan).
- Status terposting untuk tagihan belum bisa ditulis di YAML: putuskan saat merancang modul tagihan.
