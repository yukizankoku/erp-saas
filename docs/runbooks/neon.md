# Runbook — Neon (PostgreSQL)

| Item | Nilai |
|---|---|
| Organisasi / proyek | `org-late-feather-66750651` / `withered-waterfall-79816375` ("ERP-SaaS") |
| Region | `aws-ap-southeast-1` (Singapura) · PostgreSQL 18 |
| Branch default | `production` |
| Konfigurasi | `neon.ts` (policy branch) · `.neon` (link lokal, di-gitignore) |

## Variabel lingkungan (`neon env pull` → `.env.local`, tidak di-commit)

| Variabel | Pakai untuk |
|---|---|
| `DATABASE_URL` | Aplikasi — koneksi **pooled** (host `-pooler`, PgBouncer mode transaksi) |
| `DATABASE_URL_UNPOOLED` | Migrasi Alembic, `pg_dump` — koneksi **direct** |
| `DATABASE_POOL_SIZE` | `0` di serverless (Vercel) → NullPool; `>0` di server berumur panjang (VPS) |

Backend menormalisasi URL Neon untuk asyncpg (`sslmode` → `ssl`, `channel_binding` dibuang) dan mematikan
cache prepared statement agar aman di PgBouncer (`backend/app/core/db.py`).

## Perintah

```bash
neon deploy          # terapkan neon.ts ke branch tertaut + tarik env ke .env.local
neon env pull        # tarik ulang env
neon checkout dev --create   # branch pengembangan (TTL 7 hari sesuai neon.ts)
```

## Migrasi ke Neon

Alembic **tidak pernah** membaca `.env.local`: URL migrasi hanya dari environment proses
(`DATABASE_URL_UNPOOLED` → `DATABASE_URL_DIRECT` → `DATABASE_URL`) atau `-x db_url=…`, dan host tujuan dicetak
sebelum migrasi (ADR 0004). Untuk sengaja memigrasi Neon, export eksplisit dari `backend/`:

```bash
(set -a; . ../.env.local; set +a; uv run alembic upgrade head)
```

Periksa baris `alembic: database tujuan host=…` sebelum melanjutkan. Migrasi produksi yang destruktif = gerbang PO.

### Produksi lewat GitHub Actions (`db-migrate`)

Sesi agent cloud tidak bisa TCP ke Neon, jadi migrasi produksi dijalankan workflow `.github/workflows/db-migrate.yml`:

1. Push commit yang ingin dimigrasikan (biasanya `develop` terbaru) ke branch `ops/db-migrate`:
   `git push origin origin/develop:refs/heads/ops/db-migrate` (atau lewat PR/merge ke branch itu).
2. Run menunggu persetujuan di environment `db-production` → PO membuka tab Actions › run `db-migrate` ›
   **Review deployments** › Approve. Pastikan *Required reviewers* aktif di Settings › Environments.
3. Workflow: branch cadangan Neon `pre-migrate-<waktu>-<sha>` dari `production` (kedaluwarsa 7 hari) →
   `alembic current` → `alembic upgrade head` → `alembic check` → `scripts/neon_provision_roles.sh` (grants
   `app_runtime` untuk tabel baru + verifikasi login). Revisi sebelum/sesudah ada di ringkasan run.
4. Gagal di tengah: migrasi Alembic berjalan dalam transaksi (DDL PostgreSQL transaksional) sehingga revisi yang
   gagal dibatalkan; bila perlu pemulihan penuh, pulihkan dari branch cadangan (Neon console › Branches › Restore).

Migrasi destruktif (drop kolom/tabel, ubah tipe) tetap gerbang PO dan harus mengikuti pola expand → migrate → contract.

## Uji ujung-ke-ujung

Sesi agent cloud **tidak bisa** membuka koneksi TCP ke Postgres Neon (proxy hanya meneruskan HTTPS); API Neon
(`console.neon.tech`) bisa. Bukti koneksi aplikasi → Neon dijalankan oleh workflow `neon-smoke`
(`.github/workflows/neon-smoke.yml`): branch Neon sementara dari `production` → migrasi → start API →
`GET /api/v1/health/db` → hapus branch. Butuh secret repo `NEON_API_KEY`.

## Slot branch (paket Free: 10 branch/proyek)

Pemakai slot: `production`, `vercel-dev`, `preview/develop`, satu `preview/<git-branch>` per preview
deployment Vercel (integrasi Neon–Vercel; tidak dihapus saat PR merged), cadangan `pre-migrate-*`
(7 hari), dan branch sementara `ci-*` milik `neon-smoke`. Bila penuh, `neon-smoke` dan cadangan
`db-migrate` gagal `branches limit exceeded` (14 Des 2026: 10 PR terblokir 4 hari).

Penjagaan otomatis (`scripts/neon_prune_branches.py`, hanya menyentuh nama `preview/*` dan `ci-*`):
- Workflow `neon-prune` (tiap push ke `develop`, termasuk setiap merge PR): hapus preview yang git branch-nya
  tidak punya PR terbuka (lebih tua dari 1 jam), `preview/agent/lock`, dan sisa `ci-*` > 2 jam.
- `neon-smoke` dan `db-migrate` menjalankannya dengan `--ensure-free 1` sebelum membuat branch: bila
  masih penuh, preview PR terbuka yang paling lama tidak diperbarui ikut dihapus (preview PR milik run
  itu sendiri tidak). Vercel membuatnya lagi pada preview deployment PR tersebut berikutnya.
- Commit lock `agent/lock` membawa `vercel.json` `deploymentEnabled: false` (ADR 0002) dan `vercel.json`
  di develop mematikan deployment untuk `ops/db-migrate` & `ops/provision-db-roles` → tidak ada preview.
- Tidak pernah dihapus: `production`, `vercel-dev`, `preview/develop`, `preview/main`, `pre-migrate-*`,
  branch ter-protect, dan branch yang punya anak.

Cek manual: `NEON_API_KEY=… NEON_PROJECT_ID=… GITHUB_REPOSITORY=<owner>/<repo>
python3 scripts/neon_prune_branches.py --dry-run` (atau jalankan workflow `neon-prune` secara manual).
Bila paket Neon dinaikkan, set `NEON_BRANCH_LIMIT` agar script tidak menghapus terlalu dini.

## Batas paket gratis
Free plan: kuota CU-hours & transfer bulanan; bila habis, compute disuspend (SQLSTATE `53000`, HTTP `402`).
Lihat skill `neon-postgres` › Free Plan Limits.
