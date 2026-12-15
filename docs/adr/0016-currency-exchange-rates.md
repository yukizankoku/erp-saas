# ADR 0016 — Mata uang & kurs per tanggal (bagian B1)

**Status:** Diusulkan · **Kebutuhan:** PRD §7.15–7.17, P1-17 · **Issue:** #18

## Konteks
Transaksi multi-mata-uang butuh master mata uang, kurs per tanggal (termasuk kurs pajak yang terpisah), dan
konversi yang dibulatkan sesuai presisi ISO 4217. Bagian ini backend saja (tanpa route HTTP/UI).

## Keputusan
1. **`currencies`** (migrasi `0014`): tabel GLOBAL seperti `tenants` (tanpa `tenant_id`/RLS), PK `code CHAR(3)`
   (`^[A-Z]{3}$`), `name`, `minor_unit` 0..4, `active`. `app_runtime` hanya SELECT (dicabut ulang di
   `infra/sql/app_runtime.sql`); di-seed 22 kode = isi `app.core.money.CURRENCY_DECIMALS` (test menjaga
   keduanya identik). `money.py` tetap sumber presisi aplikasi — tidak diduplikasi di service.
2. **`exchange_rates`**: BaseRecord + RLS FORCE, `company_id` opsional (FK komposit tenant), FK `from/to_currency`
   ke `currencies`, `rate_date`, `rate_type` (`transaction`|`tax`, CHECK; kurs pajak tersimpan terpisah),
   `rate NUMERIC(20,10)` CHECK `> 0`, `source` (`manual`|`import`), CHECK `from <> to`. Unik parsial
   `(tenant, company, from, to, rate_type, rate_date) WHERE deleted_at IS NULL` dengan **NULLS NOT DISTINCT**
   (company NULL = kurs tenant-wide, juga unik). Grants: SELECT/INSERT/UPDATE (soft delete).
3. **`companies.functional_currency`** sudah ada (NOT NULL); migrasi hanya menambah FK ke `currencies`
   (non-destruktif; gagal bila ada kode di luar seed — periksa data sebelum deploy).
4. **Service** (`CurrencyService`, tidak commit):
   - `set_rate(...)` = upsert per kunci unik; butuh `core.currency.configure` (parameter `permissions` dari
     `AccessContext`, pola enablement). Kurs dikuantisasi 10 desimal `ROUND_HALF_EVEN`, harus `0 < kurs < 1e10`.
     Scope fail-closed: tanpa `DataScope` ditolak; kurs company butuh akses company; kurs tenant-wide butuh `all`.
   - `get_rate(from, to, on_date, rate_type, company_id)`: kurs terbaru dengan `rate_date <= on_date`; prioritas
     kurs company lalu tenant-wide; per level searah atau kebalikan (`1/kurs`, 10 desimal, half-even; searah menang
     bila tanggal sama). Mata uang sama → `1`. Tanpa kurs → `currency.rate_not_found` (422).
   - `convert(amount, from, to, on_date, ...)`: `amount × kurs` lalu `round_money` ke presisi mata uang tujuan.
   - Tanpa float: `float` ditolak (`TypeError`).
5. **Permission**: `core.currency.view`, `core.currency.configure` (aksi `manage` tidak ada di katalog; `configure`
   padanannya, sama seperti penomoran). Modul `currency` (core, bergantung `org`) terdaftar di registry.
6. `ExchangeRate` sengaja tanpa `__scope_columns__` agar baris tenant-wide terbaca semua user; scope company
   ditegakkan eksplisit di service.

## Konsekuensi / ditunda
- Tidak ada route, UI, impor massal, atau pengambilan kurs otomatis (B2+). Revaluasi & selisih kurs ada di modul akuntansi.
- Kurs "terbaru ≤ tanggal" tidak punya batas kedaluwarsa; kebijakan kurs usang diputuskan pemanggil.
