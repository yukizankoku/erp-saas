# Runbook — paket tenant (`scripts/plan.py`)

CLI operator platform untuk melihat dan mengubah `tenant_plans` (ADR 0020). Butuh kredensial **owner** database;
`app_runtime` ditolak. Tidak ada rute HTTP.

## Kredensial
Dibaca hanya dari environment, sama seperti Alembic: `DATABASE_URL_UNPOOLED` → `DATABASE_URL_DIRECT` → `DATABASE_URL`
(file `.env*` tidak dibaca; lihat `neon.md`). Jangan menaruh URL di argumen, riwayat shell, atau tiket.
Baris `database: host=… database=… user=…` (tanpa password) dicetak ke stderr — **periksa dulu** sebelum `--apply`.

## Perintah (dari root repo; `<tenant>` = slug atau UUID)
```bash
uv run --project backend python scripts/plan.py show <tenant>
uv run --project backend python scripts/plan.py assign <tenant> --plan business --status active --operator budi
uv run --project backend python scripts/plan.py assign <tenant> --plan trial --status trial \
    --trial-ends-at 2027-01-31T17:00:00+07:00 --operator budi
uv run --project backend python scripts/plan.py override <tenant> --set max_users=25 --unset max_branches --operator budi
```

- Perintah tulis bersifat **dry-run**: cetak `before`/`after` tanpa menulis. Tambahkan `--apply` untuk menulis.
- Paket: `trial`, `starter`, `business`, `enterprise`. Status: `trial`, `active`, `read_only`, `archived`,
  `purge_pending`. Status `trial` wajib punya tanggal akhir (dengan zona waktu); tanpa `--trial-ends-at` nilai lama
  dipertahankan. Tanggal yang sudah lewat berarti `effective_status` = `read_only`.
- `assign` ke `trial`/`active` mengosongkan `purge_after`. Override tetap terbawa saat paket diganti.
- `override` hanya kunci batas (bilangan bulat ≥ 0); `modules` tidak didukung. Tenant harus sudah punya baris paket.
- `--operator`: nama Anda (1-32 karakter `A-Z a-z 0-9 . _ -`; bukan e-mail).

## Jejak audit
Tiap perubahan menulis satu baris `audit_log` tenant (`plan_change`, `details.actor = platform:<operator>`) dalam
transaksi yang sama; bila audit gagal, paket tidak berubah. Perubahan tanpa selisih tidak menulis apa pun.
Nama operator terlihat oleh tenant yang membuka riwayat auditnya.

## Galat
Keluaran `error: …`, exit 1 (2 = argumen salah). `database operation failed (<kelas>, SQLSTATE …)` sengaja tanpa
pesan driver; periksa kredensial, jaringan, dan versi migrasi (`alembic current` harus ≥ 0018).
