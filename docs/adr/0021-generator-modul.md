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
| `app/modules/<modul>/generated/*` (model, schema, controller, permission, manifest, label) | selalu ditulis ulang |
| `app/modules/<modul>/services.py` (turunan `ResourceService` + kait) | hanya dibuat bila belum ada |
| Migrasi Alembic | hanya dibuat sekali; perubahan spesifikasi berikutnya lewat `alembic --autogenerate` |
| Test CRUD, permission, dan isolasi tenant | selalu ditulis ulang; test aturan bisnis ditulis di berkas lain |
| Kunci i18n `id`/`en` | hanya menambah kunci yang belum ada |
| Indeks modul hasil generate (manifest + router) | selalu ditulis ulang dari semua `module.yaml` |

- `registry.py` dan `main.py` membaca indeks itu; generator tidak menambal berkas tulisan tangan.
- `new_module.py --check` gagal bila isi `generated/` berbeda dari spesifikasi. CI menjalankannya, jadi edit manual di
  area hasil generate ketahuan.

### 3. Spesifikasi
- Skema ketat (Pydantic, kunci tak dikenal ditolak). Nama modul, model, dan field dicek dengan regex dan daftar kata
  terlarang (kata kunci Python, kolom sistem `BaseRecord`). Teks bebas (label) ditulis ke kode sebagai literal
  ter-escape, tidak pernah disisipkan mentah.
- Tipe field: `text`, `long_text`, `integer`, `quantity`, `money`, `rate`, `date`, `datetime`, `bool`, `select`, `ref`. Tipe
  angka mengikuti CLAUDE.md butir 5; tidak ada float.
- `scope: company` (default) menambah `company_id` wajib, FK komposit, dan unique per company; `scope: tenant` tanpa company.

### 4. Rujukan antar-modul
Field `ref` tidak boleh meng-query tabel modul lain. Modul pemilik mendaftarkan **target rujukan** (`exists`, `labels`,
`lookup` untuk impor) di framework; modul pemakai hanya menyebut kuncinya, mis. `org.company`. `exists` memakai scope
pemanggil, jadi data di luar scope sama dengan tidak ada. Pola ini sama dengan `customizable` dan `parent_access`.

### 5. Tahapan
- **A** (PR ini): lapisan bersama di framework; `org` pindah ke sana tanpa mengubah kontrak API.
- **B**: target rujukan, impor, dan ekspor generik (sekarang masih khusus `org`).
- **C**: `scripts/new_module.py` untuk backend, contoh spesifikasi, dan test yang meng-generate modul lalu menjalankan
  lint, mypy, migrasi, dan test hasilnya.
- **D**: halaman web, penomoran, dan approval dari spesifikasi. Sesudah itu #23 (modul contoh).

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
