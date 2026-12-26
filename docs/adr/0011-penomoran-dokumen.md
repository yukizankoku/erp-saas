# 0011 — Penomoran dokumen (CORE-SEQ-01/02)

**Status:** Diusulkan (5 Des 2026) · **Rujukan:** issue #15, PRD §7.20 CORE-SEQ-01/02, ADR 0004, ADR 0010
(migrasi `0010`; HTTP API `/api/v1/numbering` tersedia sejak #178)

## Konteks
Dokumen (faktur, PO, jurnal, ...) butuh nomor berurutan per company/cabang/tipe, berformat konfigurasi, reset per
periode, tanpa nomor ganda saat banyak transaksi paralel, dan (untuk dokumen resmi) tanpa lubang: transaksi yang
dibatalkan tidak boleh menghabiskan nomor.

## Keputusan
1. **Tabel** (`app/modules/numbering/`, keduanya `BaseRecord` + RLS + FK komposit): `number_series` (company, cabang NULL,
   `doc_type`, `pattern`, `reset_period` never|yearly|monthly, `gapless`, `device_id` NULL untuk POS offline kelak, `active`)
   dan `number_series_counters` (`series_id`, `period_key`, `next_value`). Unik seri per
   `(tenant, company, branch, doc_type, device) WHERE deleted_at IS NULL` memakai `NULLS NOT DISTINCT` (PG 15+; CI PG 17)
   agar NULL tidak lolos sebagai "berbeda". Unik counter per `(tenant, series, period_key)`. `app_runtime`: SELECT/INSERT/
   UPDATE saja (tanpa DELETE/TRUNCATE; `infra/sql/app_runtime.sql` mencabut ulang, idempoten).
2. **Pola:** token `{COMPANY}` `{BRANCH}` `{YYYY}` `{YY}` `{MM}` `{DD}` dan tepat satu `{SEQ:n}` (zero-pad lebar n ≤ 18;
   melebihi lebar = memanjang, tidak dipotong). Literal dibatasi `A-Za-z0-9`, spasi, `/ _ . -`. Divalidasi saat seri
   dibuat/diubah (`InvalidPattern`, 422). **Reset yearly wajib memuat `{YYYY}`/`{YY}`; monthly wajib tahun + `{MM}`** — kalau
   tidak, dua periode menghasilkan nomor dokumen sama. `{BRANCH}` tanpa cabang saat penerbitan → `NumberingContextInvalid`.
   `doc_type` = `[a-z][a-z0-9_.]{0,63}`. `reset_period` tak bisa diubah setelah seri punya counter (kunci periode lama
   akan bertabrakan); untuk mengganti, nonaktifkan seri dan buat baru.
3. **Periode** dihitung di zona waktu **cabang bila diisi, kalau tidak company** (`Company.timezone` sudah ada; i18n/TZ lanjutan
   di #18). `at` wajib timezone-aware (default `now(UTC)`); kunci periode `YYYY` / `YYYY-MM` / `-`.
4. **Resolusi seri** (`next_number(doc_type, company_id, branch_id, device_id, at)`): seri aktif paling spesifik —
   device cocok didahulukan, lalu cabang cocok, lalu seri company umum. Cabang harus milik company.
5. **Konkurensi/gapless:** counter diambil dengan `SELECT ... FOR UPDATE` lalu `UPDATE` di **transaksi pemanggil**; commit
   pemanggil = nomor terpakai, rollback = nomor kembali (tidak ada lubang). Transaksi paralel pada seri yang sama
   antre di row lock (trade-off: serialisasi per seri+periode sampai commit — jaga transaksi dokumen tetap pendek).
   Counter periode baru dibuat race-safe: `INSERT` di savepoint; pemanggil kedua menunggu di unique index, lalu (commit
   pemanggil pertama) kena unique violation → ambil baris itu dengan lock, atau (rollback) insert-nya sendiri berhasil.
   Tidak memakai `INSERT ... ON CONFLICT`/DML Core karena `orm_filter` menolaknya untuk tabel `BaseRecord`.
   Flag `gapless` saat ini penanda kebijakan: kedua mode memakai mekanisme transaksional yang sama (non-gapless belum
   dibuat independen-commit; opsi optimasi bila kontensi menjadi masalah).
6. **Audit:** perubahan seri diaudit otomatis (ADR 0010). Counter `__audit_disabled__` (satu UPDATE per nomor = noise;
   jejaknya sudah ada pada dokumen bernomor).
7. **Permission:** `core.numbering.view` dan `core.numbering.configure` (aksi `manage` tidak ada di katalog; `configure`
   padanannya). HTTP API: `/api/v1/numbering/series` (list/get/buat/ubah, If-Match) dan `/preview` (SEQ contoh 1, tanpa
   tulis/lock). Scope data company+cabang berlaku: seri company (cabang NULL) hanya untuk scope company penuh;
   `next_number` tidak dibatasi scope seri, sehingga pemanggil ber-scope cabang tetap memakai seri company.

8. **Penguncian seri (TOCTOU):** `next_number` mengambil baris seri `FOR SHARE` sebelum counter; `update_series`
   mengambilnya `FOR UPDATE` sebelum cek `reset_period`/counter. Penerbitan nomor pertama yang belum commit
   tidak bisa dilewati perubahan `reset_period` (`ResetPeriodLocked`). Pemanggil yang mengambil **beberapa seri
   dalam satu transaksi wajib mengurutkannya secara tetap** (mis. per `doc_type`) agar tidak deadlock.
9. **Keamanan render:** kode `{BRANCH}`/`{COMPANY}` hanya boleh `[A-Za-z0-9_.-]` (tanpa `/`, `{}`, spasi, karakter
   kontrol/bidi) — dicek saat render, sebelum counter naik, bukan di schema org. Nomor hasil render dibatasi 64 karakter:
   dicek saat render (batas keras) dan saat pola dibuat dengan anggaran terburuk (kode org 16, SEQ ≥ 9 digit).
   Lebar `{SEQ:n}` 1..18 (`n = 0` ditolak). Unique violation dianggap balapan periode baru hanya bila nama
   index-nya index counter; selain itu di-raise ulang.

## Konsekuensi
Nomor selalu konsisten dengan dokumen yang tersimpan; throughput per seri dibatasi durasi transaksi. POS offline kelak
memakai seri ber-`device_id` (rentang per perangkat) tanpa mengubah skema.

## Alternatif
PostgreSQL `SEQUENCE` (tak mengembalikan nomor saat rollback, tak mendukung reset periode/tenant dinamis); `INSERT ... ON
CONFLICT DO UPDATE RETURNING` (ditolak guard ORM, ADR 0004 §7a); counter non-transaksional (menyisakan lubang).
