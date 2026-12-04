# Runbook — partisi `audit_log`

`audit_log` dipartisi bulanan menurut `occurred_at` (UTC); ADR 0010. Migrasi `0009` membuat 2026-12 s.d. 2028-12 +
`audit_log_default`. Jalankan helper sebagai **role owner** (bukan `app_runtime`; EXECUTE dicabut dari PUBLIC).

## Membuat partisi bulan berikutnya (lakukan ≥ 1 bulan sebelumnya; idempoten)
```sql
SELECT audit_log_create_partition('2029-01-01');  -- satu bulan
SELECT audit_log_create_partition(m::date)         -- rentang
FROM generate_series('2029-01-01'::date, '2029-12-01'::date, interval '1 month') AS m;
```
Helper membuat `audit_log_yYYYYmMM`, mengaktifkan RLS ENABLE + FORCE + policy `tenant_isolation`, dan mencabut semua hak
`app_runtime` pada partisi itu (akses hanya lewat induk). Setelah menjalankannya, `psql -f infra/sql/app_runtime.sql`
(idempoten) memverifikasi ulang hak.

**Dilarang** membuat partisi dengan `CREATE TABLE ... PARTITION OF audit_log` polos: partisi itu tanpa RLS/FORCE/policy dan
hak default `app_runtime` (DML penuh). Selalu lewat `audit_log_create_partition`; meta-test `test_rls_meta` gagal bila ada yang lolos.

## Memeriksa
```sql
SELECT inhrelid::regclass, pg_get_expr(c.relpartbound, c.oid) FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
WHERE inhparent = 'audit_log'::regclass ORDER BY 1;
SELECT count(*) FROM audit_log_default;  -- harus 0; > 0 = ada partisi bulan yang terlambat dibuat
```
Bila `audit_log_default` berisi baris bulan X, `CREATE ... PARTITION` bulan X gagal: pindahkan baris (owner) lalu buat partisi.

## Retensi (tindak lanjut — bagian B)
Retensi per paket (mis. 12/24/60 bulan) = `ALTER TABLE audit_log DETACH PARTITION ...` lalu arsip/`DROP` oleh owner; belum
diotomatisasi. Aplikasi tak punya hak DELETE/TRUNCATE. Job pembuat partisi otomatis juga menyusul.
