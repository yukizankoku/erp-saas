# Runbook — paket tenant (`scripts/plan.py`)

CLI operator platform untuk melihat dan mengubah `tenant_plans` (ADR 0020). `assign`/`override` butuh kredensial **owner**
database (`app_runtime` ditolak); `show` juga berjalan dengan `app_runtime`. Tidak ada rute HTTP.

## Kredensial
Dibaca hanya dari environment, sama seperti Alembic: `DATABASE_URL_UNPOOLED` → `DATABASE_URL_DIRECT` → `DATABASE_URL`
(file `.env*` tidak dibaca; lihat `neon.md`). Jangan menaruh URL di argumen, riwayat shell, atau tiket.
Baris `database: host=… database=… user=… (current_database=… current_user=…)` (tanpa password) dicetak ke stderr, dan
baris `tenant: <uuid> slug=… name=…` ke stdout — **periksa keduanya** sebelum `--apply`. Karakter khusus di password
sebaiknya di-percent-encode (`@` wajib: `%40`).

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
  `purge_pending`. Status `trial` wajib punya tanggal akhir (dengan zona waktu) **di masa depan**; tanpa
  `--trial-ends-at` nilai lama dipertahankan, dan ditolak bila sudah lewat. Tahun harus 2000-9998.
- Referensi yang sekaligus id satu tenant dan slug tenant lain ditolak; pakai slug tenant yang dimaksud.
- `assign` ke `trial`/`active` mengosongkan `purge_after`. Override tetap terbawa saat paket diganti.
- `override` hanya kunci batas (bilangan bulat ≥ 0); `modules` tidak didukung. Tenant harus sudah punya baris paket.
- `--operator`: nama Anda (1-32 karakter `A-Z a-z 0-9 . _ -`; bukan e-mail). Nilai ini **pernyataan sendiri, tidak
  diautentikasi**; yang membatasi akses adalah kredensial owner.
- `--apply` menghitung ulang dari baris saat itu (bukan dari hasil dry-run): bandingkan `before`/`after`-nya dengan
  dry-run.

## Siklus trial (`lifecycle`)
```bash
uv run --project backend python scripts/plan.py lifecycle           # dry-run: daftar tenant yang akan berubah
uv run --project backend python scripts/plan.py lifecycle --apply
```
- Trial yang lewat tenggat disimpan sebagai `read_only`; paket `trial` yang sudah 30 hari `read_only` menjadi
  `archived`. Tenant trial H-3/H-1 mendapat pengingat (sekali per tenggat) lewat job `plans.trial_reminder`.
- `read_only` pada paket berbayar tidak pernah diarsipkan otomatis, dan tidak ada yang di-purge: purge tetap manual.
- Aman diulang atau dijalankan bersamaan. Satu tenant gagal tidak menghentikan yang lain; id-nya dicetak, exit 1.
- Pengingat hanya **diantre**: baru terkirim setelah pekerja job (`get_job_runner`) dijalankan, yang belum ada.
- Tenant `archived` kehilangan akses baca, dan rute ekspor data belum ada. Sebelum ekspor tersedia, periksa dry-run dan
  hubungi tenant yang akan diarsipkan lebih dulu.
- Belum terjadwal. Tanpa dijalankan, trial tetap terkunci baca-saja tepat waktu (status efektif); yang tertunda hanya
  arsip dan pengingat. Jalankan sekali sehari supaya H-3 dan H-1 tidak terlewat.

## Jejak audit
Tiap perubahan menulis satu baris `audit_log` tenant (`plan_change`, `details.actor = platform:<operator>`) dalam
transaksi yang sama; bila audit gagal, paket tidak berubah. Perubahan tanpa selisih tidak menulis apa pun.
Nama operator terlihat oleh tenant yang membuka riwayat auditnya.

## Galat
Setelah koneksi terputus atau galat yang tidak jelas, jalankan `show` **sebelum mengulang**: perubahan mungkin sudah
ter-commit. `the change WAS COMMITTED` = sudah tersimpan, hanya pencetakan hasilnya yang gagal.
Keluaran `error: …`, exit 1 (2 = argumen salah). `database operation failed (<kelas>, SQLSTATE …)` sengaja tanpa
pesan driver; periksa kredensial, jaringan, dan versi migrasi (`alembic current` harus ≥ 0018).
