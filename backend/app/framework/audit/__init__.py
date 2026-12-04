"""Audit trail append-only (CORE-AUD-01/02/04, ADR 0010).

Pemakaian umum cukup lewat `TenantRepository`: setiap create/update/soft delete/restore model
`BaseRecord` otomatis menulis satu baris `audit_log` di transaksi yang sama (`recorder`). Aksi lain
(print/export/import/approve/login) lewat `record_event`. Konteks request (`AuditContext`) diisi
middleware; tanpa request, sumber = `system`.
"""
