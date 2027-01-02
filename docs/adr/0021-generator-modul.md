# 0021 — Generator modul & lapisan sumber daya bersama

**Status:** Diusulkan (29 Des 2026) · **Kebutuhan:** PRD §5.10 butir 6, §6.3 · **Issue:** #22 (dipakai #23) ·
**Rujukan:** ADR 0004, 0008, 0012, 0013, 0014, 0015, 0019, 0020

## Konteks
Fase 2 dan seterusnya berisi belasan modul yang sebagian besar layarnya CRUD standar. PRD meminta generator dari
spesifikasi YAML yang hasilnya langsung lulus CI, dan yang boleh dijalankan ulang tanpa menimpa logika bisnis. Modul
`org` membuktikan polanya, tetapi ±400 barisnya (urutan pemeriksaan, field kustom, grammar list, konflik versi) akan
tersalin ke setiap modul bila generator menyalin apa adanya. Kode salinan sulit diperbaiki: satu bug keamanan harus
diperbaiki di setiap modul.

## Keputusan

### 1. Perilaku di framework, bukan di hasil generate
- `framework/resource_schemas.py`: `CleanInput`, `PatchInput`, `RecordRead`, `ListPage`, `CustomFieldsIn`.
- `framework/resource.py`: `ResourceRepository` (grammar list), `ResourceService` (get/list/create/update/soft_delete),
  `read_records`, `page_meta`. Modul menulis aturannya di dua kait: `validate(values, record)` dan `before_delete(record)`.
- **Urutan pemeriksaan tetap** dan diuji: terlihat (404) → scope tulis (403) → versi (409) → field kustom → aturan modul →
  simpan. Pada create: scope tulis (403) → aturan modul → field kustom → simpan. Dengan begitu galat tidak
  membocorkan keberadaan data di luar scope.
- `org` memakai lapisan yang sama (`Branch`, `Warehouse` penuh; `Company` memakai helper karena punya aturan logo dan
  scope penuh). Jadi lapisan ini diuji oleh suite yang sudah ada.

### 2. Yang dihasilkan dan aturan jalan ulang
Spesifikasi disimpan di `app/modules/<modul>/module.yaml` dan menjadi sumber kebenaran.

| Berkas | Jalan ulang |
|---|---|
| `app/modules/<modul>/generated/*` (model, schema, repository, controller, permission, manifest, label) | selalu ditulis ulang |
| `app/modules/<modul>/<sumber daya>_service.py` (turunan `ResourceService` + kait) | hanya dibuat bila belum ada |
| Migrasi Alembic | hanya dibuat sekali; perubahan spesifikasi berikutnya lewat `alembic --autogenerate` |
| Kunci i18n `id`/`en` | hanya menambah kunci yang belum ada |
| `app/modules/generated.py` (manifest + router) dan `app/core/plans/generated_modules.py` | selalu ditulis ulang dari semua `module.yaml` |

Uji isolasi tenant tidak ditulis per modul: `tests/isolation/generated.py` menurunkannya dari registry untuk setiap
sumber daya hasil generate. Rute tambahan yang ditulis tangan tetap wajib punya entri di `tests/isolation/specs.py`.

- `registry.py`, `main.py`, dan `migrations/env.py` membaca indeks itu; generator tidak menambal berkas tulisan tangan.
- `new_module.py --check` gagal bila isi `generated/` berbeda dari spesifikasi. CI menjalankannya, jadi edit manual di
  area hasil generate ketahuan.

### 3. Spesifikasi
- Skema ketat (Pydantic, kunci tak dikenal ditolak). Nama modul, model, dan field dicek dengan regex dan daftar kata
  terlarang (kata kunci Python, kolom sistem `BaseRecord`). Teks bebas (label) ditulis ke kode sebagai literal
  ter-escape, tidak pernah disisipkan mentah.
- Tipe field: `text`, `long_text`, `integer`, `quantity`, `money`, `rate`, `date`, `bool`, `select`, `ref`. Tipe
  angka mengikuti CLAUDE.md butir 5; di JSON berupa teks, dan angka pecahan JSON (float) ditolak.
- `scope: company` (default) menambah `company_id` wajib, FK komposit, dan unique per company; `scope: tenant` tanpa company.
  Karena unik per company, kode yang sudah dipakai di cabang yang tidak terlihat pengguna tetap ditolak (409).
- `unique: true` (hanya `text`): tidak boleh kembar di antara data aktif, per company atau per tenant sesuai `scope`.
  Nilai kembar → 422 `record.field_invalid` yang menunjuk field itu, di form maupun di kolom impor. Tidak boleh dipakai
  untuk data pribadi: penolakannya memberi tahu bahwa nilai itu ada di data lain.
- `unique_together: [[field_a, field_b]]` (#421): gabungan yang tidak boleh kembar di antara data aktif, per company atau
  tenant. Galatnya menunjuk field terakhir. Semua fieldnya wajib diisi, karena
  nilai kosong tidak pernah dianggap kembar. Field pribadi ditolak, dengan alasan yang sama seperti `unique`.
- `min: 0` (boleh sama) atau `above: 0` (harus lebih) untuk tipe angka: batas di input dan `CHECK` di tabel.
- `example` mengganti nilai contoh di template impor (`""` = kosong). Uji isolasi membuat data dari contoh ini, jadi
  contoh yang melanggar aturan modul ketahuan di CI.
- `pages` mendaftarkan halaman yang ditulis tangan di modul itu (mis. periode akuntansi): menu, alamat, dan izinnya
  saja. Tabel, rute API, dan halaman web-nya ditulis sendiri, di luar `generated/`.
- `personal: true` WAJIB untuk field berisi data pribadi atau catatan bebas tentang orang: nilainya tidak ditulis ke log
  audit, yang tidak bisa dihapus (ADR 0010 §6). Setiap field teks harus menyatakan `personal`, `true` maupun `false`;
  begitu juga tipe lain yang namanya lazim untuk data pribadi (tanggal lahir, gaji, agama, dst.).
  Field `personal: true` juga tidak dipakai mencari di Recycle Bin (`__recycle_search__`, #445); pencarian daftar
  sumber daya itu sendiri tetap boleh memakainya.
- `parent: <sumber daya>` (satu tingkat, sesama modul, keduanya ber-company, #422) menjadikan sumber daya data rincian
  master, mis. alamat kontak. Butuh tepat satu field `ref` wajib ke induk, yang tidak bisa diubah setelah dibuat. Cabang/gudang
  tidak ditulis di spesifikasi: diwarisi dari induk (`__inherits__`), tidak diterima dari klien, dan ikut berubah dalam
  transaksi yang sama. Hapus, pulih, dan purge induk membawanya (`__detail_children__`). Ini BUKAN baris dokumen (§10):
  mengubahnya tidak menyentuh versi atau persetujuan induk, jadi jangan dipakai untuk isi dokumen.

### 4. Rujukan antar-modul, impor, dan ekspor
Modul pemilik mendaftarkan sumber dayanya sekali: `resources.register(Resource(key, service, labels, examples))`
(`framework/resource_registry.py`). Dari pendaftaran itu framework menyediakan:
- **Rujukan.** Field `ref` cukup menyebut kunci target, mis. `FieldUI(ref="org.company")`; modul pemakai tidak pernah
  meng-query tabel modul lain. `ResourceService` memeriksa setiap rujukan sebelum `validate`: target harus terlihat dalam
  scope pemanggil dan milik company yang sama. Tak ada, terhapus, tenant lain, dan di luar scope = satu galat 422 yang sama.
  Record tanpa company tidak boleh menunjuk target ber-company, karena nama target akan terbaca pengguna company lain.
- **Hapus.** Record yang masih dirujuk data aktif sumber daya mana pun tidak bisa dihapus: 409 `record.in_use`, dan
  `errors[].loc` menyebut jenis datanya (#320). Pemeriksaannya mencakup seluruh tenant, juga data di luar scope pemanggil
  dan modul yang sedang nonaktif. Relasi pada field kustom tidak dihitung: nilainya terbaca kosong setelah targetnya
  dihapus. Tabel yang tidak terdaftar juga tidak; test menuntut setiap FK ke sumber daya terdaftar punya `ref` atau
  alasan tertulis di daftar pengecualian. Penghapus mengunci barisnya `FOR UPDATE`, penulis rujukan `FOR KEY SHARE`, jadi
  keduanya tidak bisa lolos bersamaan. Service tulisan tangan memanggil `used_by` sendiri (contoh: `CompanyService`).
- **Nama target.** `read_records` mengisi `<kolom>_label` bila schema baca memintanya.
- **Impor dan ekspor.** `ResourceImport` dan `export_resource` (`framework/resource_files.py`) berlaku untuk semua sumber
  daya terdaftar. Kunci pencocok impor = `code` (ditambah company bila ada).

Pagar supaya modul baru tidak salah diam-diam:
- Pendaftaran gagal saat startup bila kolom `company_id`, `branch_id`, atau `warehouse_id` tidak dipetakan ke scope, bila
  `company_id` bisa diubah, atau bila kolom FK yang bisa diisi tidak punya `ref`.
- Startup gagal (`resources.check()`) bila rujukan menunjuk data yang dibatasi per cabang/gudang sedangkan record
  perujuknya tidak, mis. alamat → pelanggan tanpa `branch_id` sendiri: pengguna satu cabang akan membaca data cabang lain.
  Generator menolak spesifikasi seperti itu lebih awal.
- Meta-test: setiap turunan `ResourceService` di `app` terdaftar, dan setiap kunci `ref` punya target.
- `TenantRepository.update` menolak dokumen terposting (`record.posted_locked`), seperti `soft_delete`.
- Baris dokumen terkunci bersama dokumennya, juga terhadap perubahan atribut ORM langsung (§10).
- Modul hasil generate adalah modul non-core: setiap rute memakai `require_module`, dan modul otomatis masuk semua
  paket, termasuk Trial (keputusan PO 29 Des 2026, ADR 0020 Keputusan 12).
- Migrasi modul memberi izin barunya ke role Admin tenant lama (`app/core/iam/admin_sync.py`, Keputusan PO 10 di ADR 0020).
- Generator mengirim `access` di setiap panggilan create/update/list. Tanpa `access`, service menganggapnya
  penulisan sistem dan tidak menegakkan field kustom wajib.

### 5. Tahapan
- **A** (selesai): lapisan bersama di framework; `org` pindah ke sana tanpa mengubah kontrak API.
- **B** (selesai): registry sumber daya, pemeriksaan rujukan, impor, dan ekspor generik.
- **C** (selesai): `scripts/new_module.py` untuk backend, contoh spesifikasi, dan `scripts/check_generator.sh` (CI) yang
  meng-generate modul di salinan repo lalu menjalankan lint, mypy, migrasi, dan test hasilnya.
- **D** (selesai): D-1 halaman web generik (§6), D-2 penomoran (§7), D-3 approval (§8).
- **Modul contoh** (#23): `app/modules/contacts` dibuat murni oleh generator dari `module.yaml`-nya. Satu-satunya tambahan di luar
  hasil generate adalah ikon menu di `web/src/shell/icons.tsx`. `tests/integration/test_contacts.py` menguji semua fitur
  "di setiap menu" pada modul itu; `scripts/module_specs/demo.yaml` dipakai `check_generator.sh` untuk membuat modul kedua
  yang merujuk Kontak di salinan repo.
  Generator juga menulis nama jenis data (`audit.entity.<tabel>`) untuk Log Audit dan Recycle Bin; pilihan jenis di Recycle Bin
  datang dari server (`models`), jadi hanya memuat jenis yang boleh dilihat pengguna.

### 6. Halaman web tanpa kode per modul
- `MenuItem.model` menyebut kunci model `__ui__`. `GET /modules/menu` meneruskannya, dan `MenuRoute` membuka halaman
  `ModelRecords` untuk model itu: daftar, cari, filter, kelompok, impor, ekspor, tambah, ubah, riwayat, dan hapus.
  Kolom, isian, dan tombol berasal dari metadata (ADR 0019); server tetap yang memutuskan izin.
- Record dibuka lewat `?id=<uuid>` (`?id=new` = tambah), jadi bisa ditautkan dari notifikasi dan email. Daftar tetap
  terpasang di belakang form, sehingga posisi gulir dan filter bertahan.
- Modul yang butuh layar khusus mendaftarkan rutenya di `web/src/routes.tsx`; rute itu menang atas halaman generik.
- Tambahan kecil di atas daftar (mis. pemasangan bagan akun) didaftarkan per kunci model di
  `web/src/records/pageIntro.ts` dan dimuat malas, jadi halaman generiknya tetap satu.
- Test backend memastikan setiap `MenuItem.model` punya metadata dan memakai izin `view` yang sama.

### 7. Nomor otomatis dari seri penomoran
- `numbering: true` di spesifikasi memberi model `__numbered__ = True`. `code` yang dikosongkan saat membuat record diisi
  dari seri penomoran (ADR 0011) dengan jenis dokumen = kunci model, mis. `contacts.contact`. Kode yang diketik tetap
  dipakai apa adanya. Hanya untuk data per company; bila record punya cabang, seri cabang itu didahulukan.
- `ResourceService.create` mengambil nomor paling akhir, setelah scope, rujukan, aturan modul, dan field kustom lolos.
  Kunci seri jadi ditahan sesingkat mungkin, dan isian yang ditolak tidak menghabiskan nomor.
- Nomor yang sudah dipakai kode manual dilewati (`next_number(taken=...)`), juga bila record itu di cabang yang tidak
  terlihat penulis. Tanpa ini penerbitan macet: simpan gagal, rollback mengembalikan nomor yang sama, dan seterusnya.
- Tanpa seri aktif, simpan ditolak (`numbering.series_unavailable`). Seri tidak dibuat otomatis, karena pola nomor adalah
  keputusan admin; `GET /numbering/doc-types` memberi saran jenis dokumennya.
- Impor tetap mewajibkan `code`, karena kolom itu kunci pencocoknya. Dokumen yang nomornya tidak boleh diketik (faktur,
  jurnal) menolak `code` di `validate`; opsi khususnya ditambahkan bersama modul dokumen pertama.

### 8. Persetujuan dari spesifikasi
- `approval: {amount: <field money>}` (atau `{}` tanpa nominal) memberi model `__approval__` serta kolom `approval_status` dan `approval_editors` (ADR 0018 §6),
  dengan jenis dokumen = kunci model dan `names` = label model untuk teks notifikasi (#337). Cabang record ikut menjadi syarat alur. Hanya untuk data per company.
- Controller hasil generate mendapat `POST /{id}/submit`: izin `edit` modul itu (ADR 0018 §8) dan `If-Match`. Urutannya
  terlihat (404) → scope tulis (403) → versi (409) → kait `before_submit(record)` → engine. Baris dikunci lebih dulu,
  jadi yang diajukan persis versi yang dilihat pengaju. Tunggu kunci paling lama 3 detik, lalu 409; `before_submit` tidak
  boleh mengunci dokumen lain atau mengambil nomor. Endpoint tulisan tangan memakai `approval/submission.py` yang sama.
- **Persetujuan hanya berlaku untuk isi yang disetujui.** Record `approved` yang diubah lewat `ResourceService.update` (form,
  API, atau impor) kembali ke `draft` dan harus diajukan lagi. Simpan tanpa perubahan tidak menggugurkannya. Tanpa aturan
  ini, nominal bisa dinaikkan setelah disetujui. Kode modul yang menulis lewat repository (mis. posting) harus memakai
  `keep_approval(record)` dan tidak boleh meneruskan isian pengguna; tanpa itu penulisannya ditolak (ADR 0018 §5, #311).
- Halaman generik menampilkan arti status, tombol ajukan, dan riwayat persetujuan (panel `approval`). Isian terkunci pada
  status `locked`, dan perubahan harus disimpan dulu sebelum bisa diajukan.
- Tanpa alur yang cocok, record langsung disetujui dan peristiwanya tercatat di riwayat audit record itu.
- Registry menolak saat startup bila jenis dokumen tidak sama dengan kunci, bila record tanpa company, atau bila schema tulis
  memuat kolom status. `GET /approval/document-types` memberi saran jenis dokumen untuk form alur.

### 9. Lampiran
Setiap model hasil generate menyatakan `__attachment_parent__` = kuncinya. Hak akses, penghapusan, dan pemulihannya mengikuti
record induk tanpa kode modul (ADR 0009, addendum #23).

### 10. Dokumen dan barisnya (#341)
`framework/documents.py` menjaga isi dokumen di `before_flush`, jadi semua jalur tulis ORM ikut diperiksa.
Menyimpan dokumen beserta barisnya dalam satu permintaan (`lines`): [ADR 0024](0024-dokumen-dengan-baris.md).
- **Dokumen** = model ber-`__approval__`, atau yang bisa terposting (`is_posted()`/`__posted_statuses__`). **Barisnya** = anak di
  `__recycle_children__`, berapa pun tingkatnya (pajak → baris → faktur). Tidak ada deklarasi tambahan.
- Menambah, mengubah, menghapus, atau memulihkan baris mengikuti keadaan dokumennya:

  | Keadaan dokumen | Baris berubah |
  |---|---|
  | terposting | ditolak, 422 `record.posted_locked` |
  | menunggu persetujuan | ditolak, 409 `record.approval_pending` |
  | disetujui | lewat `ResourceService` atau Recycle Bin: dokumen kembali ke `draft`; kode modul memilih `keep_approval(dokumen)`; tanpa pilihan ditolak |
  | lainnya | boleh |

- Pengubah baris dicatat di `approval_editors` dokumennya, jadi ia tidak bisa menyetujuinya (Keputusan PO #310).
- `version` dokumen naik setiap barisnya berubah. Yang mengajukan atau memposting dengan versi lama mendapat 409, jadi yang
  disahkan selalu isi yang sudah dilihat. Form dokumen yang sedang terbuka perlu dimuat ulang setelah barisnya diubah orang lain.
- **Kunci:** baris dokumen dikunci (`FOR NO KEY UPDATE`, tunggu maks. 3 detik → 409) sebelum barisnya ditulis, lalu statusnya
  dibaca ulang dari database. Urutannya selalu dokumen dulu; `ResourceRepository.locked` melakukan hal yang sama untuk baris.
  Bila sesi memegang salinan dokumen yang lebih lama, penulisnya mendapat 409. Kode yang memposting memanggil `locked(id)`
  dulu, baru memeriksa isi dan statusnya.
- **Jurnal balik:** `amend_posted(dokumen, "kolom", ...)` membuka hanya kolom yang disebut, mis. tautan ke jurnal baliknya.
  Dokumennya harus tetap terposting, dan barisnya tetap terkunci. Jurnal baliknya sendiri boleh disimpan langsung terposting
  bersama barisnya dalam satu flush.
- Baris yang terhapus atau pulih bersama dokumennya bukan perubahan isi. Baris yang dihapus sendiri bisa di-purge, tetapi yang
  terhapus bersama dokumennya hanya ikut purge dokumennya (`recycle.purge_blocked`): yang pulih harus utuh.
- Baris tidak bisa pindah ke dokumen lain: hapus lalu buat baru.
- **Startup gagal** (`check_documents()`) bila baris punya lampiran sendiri, bila dokumen dan barisnya dihubungkan `relationship()`,
  bila schema ubah memuat kolom dokumennya, bila keadaan terposting tidak terbaca dari kolomnya (`is_posted` bukan metode,
  `__posted_statuses__` tanpa kolomnya), atau bila ada FK ke dokumen yang tidak jelas maksudnya. FK semacam itu harus berupa
  baris (`__recycle_children__`), rujukan (`FieldUI(ref=...)`), atau tautan (`__document_links__`). FK wajib ke dokumen yang bisa
  terposting tidak cukup dengan `ref`, karena biasanya itu baris yang lupa dideklarasikan.
- **Batas:**
  - `text()` dan `connection().execute()` tidak melewati penjaga ini, sama seperti penjaga persetujuan (ADR 0018 §5). Modul jurnal
    perlu mempertimbangkan trigger database.
  - Menyimpan banyak baris satu per satu mengunci dan menaikkan versi dokumen setiap kali; simpan sekaligus dalam satu flush.
  - Transaksi yang menulis baris beberapa dokumen dalam beberapa flush bisa deadlock dengan transaksi serupa; hasilnya 409.
  - Dokumen yang hanya ber-`__approval__`: FK wajib ke sana yang ber-`ref` dianggap rujukan biasa (mis. kontak). Bila itu
    sebenarnya baris isi, startup tidak memperingatkan; daftarkan di `__recycle_children__`.
  - Model yang sekaligus dokumen dan baris dokumen lain aman, tetapi mengajukannya saat induknya disetujui adalah galat program.

## Konsekuensi
- Perbaikan di `ResourceService` berlaku ke semua modul sekaligus; sebaliknya, regresi di sana juga. Karena itu perubahan
  lapisan ini wajib menjalankan suite penuh dan review keamanan.
- Modul dengan alur khusus (mis. dokumen terposting) tetap boleh menulis service sendiri dan memakai helper-nya saja.
- Hapus gudang kini memeriksa scope sebelum versi, sama dengan cabang: di luar scope tulis dengan versi basi → 403,
  sebelumnya 409.

## Alternatif yang ditolak
- **Menyalin kode penuh per modul**: hasilnya mudah dibaca, tetapi perbaikan harus diulang di setiap modul.
- **Endpoint CRUD generik saat runtime** (tanpa kode per modul): OpenAPI dan klien TypeScript kehilangan tipe, dan rute
  tidak lagi terlihat di test isolasi per rute (ADR 0019 menolaknya dengan alasan sama).
- **Penanda "area generate" di dalam satu berkas**: rapuh saat digabung git; pemisahan berkas lebih jelas.
- **Mesin template (Jinja)**: dependensi baru untuk teks yang cukup dibuat dengan f-string.
- **Meng-generate halaman React per modul**: setiap perbaikan tampilan harus diulang di semua modul, dan ukuran bundle
  naik per modul.
