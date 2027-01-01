# 0020 — Paket & entitlement tenant (kuota, retensi, modul)

**Status:** Diterima (25 Des 2026, keputusan PO di chat) · **Kebutuhan:** PRD §12 (trial, paket, siklus akhir trial), CORE-MOD-02,
CORE-AUD-04, CORE-ATT-03, CORE-IMX-07 · **Issue:** #165 (terkait #26 signup) ·
**Rujukan:** ADR 0004, 0008, 0009, 0010, 0012, 0013, 0017

## Konteks
Beberapa kebutuhan P1 berbunyi "sesuai paket", tetapi konsep paket belum ada di kode:
- Kuota lampiran per tenant = konstanta `Settings.attachment_tenant_quota_bytes` (2 GiB untuk semua tenant), dicek di
  `framework/attachments/service.py` setelah `used_bytes()` mengunci advisory `attachments-quota:<tenant>`; galat
  `attachment.quota_exceeded` (422).
- Modul non-core default nonaktif tanpa baris `tenant_modules` (ADR 0012 §2, fail-closed), tetapi siapa pun yang punya
  `core.modules.configure` dapat menyalakan modul apa saja — tidak ada batas paket.
- Retensi audit "dapat diatur per paket" (CORE-AUD-04) ditunda ADR 0010 ke bagian B; partisi bulanan dipakai bersama
  **semua** tenant, sehingga `DROP` partisi tidak bisa berbeda per tenant.
- Trial (PRD §12) membatasi user/company/branch/gudang dan punya siklus trial → baca-saja → arsip → purge; tabel global
  `tenants` hanya punya `status` (`'active'`, runtime SELECT saja) tanpa tanggal trial.
- Import (CORE-IMX-07) butuh batas jumlah baris per paket.

Tanpa satu sumber kebenaran, tiap area akan menambah konstanta/flag sendiri dan tenant dapat melampaui batas lewat
balapan request paralel atau jalur alternatif (restore Recycle Bin, provisioning, import).

## Keputusan

### 1. Katalog paket = kode (sumber kebenaran), bukan tabel yang bisa diedit
- `app/core/plans/catalog.py`: dataclass beku `Plan(code, entitlements: Entitlements)`; `PLANS = {"trial", "starter",
  "business", "enterprise"}`. Perubahan angka = PR + review + deploy (ter-versi di git, teruji, ter-audit lewat riwayat
  commit). **Tidak ada** tabel katalog yang bisa diubah runtime, jadi `app_runtime` mustahil mengubah paket.
- Meta-test: setiap kunci entitlement ada di semua paket, tipe benar, dan setiap `module_key` di allowlist terdaftar di
  registry dan non-core (core selalu aktif); `plan_code` yang dipakai di DB harus ada di katalog (CHECK di migrasi).
- Paket yang dihapus dari katalog harus lewat migrasi yang memindahkan tenant lebih dulu (CHECK menolak kode tak dikenal).

### 2. Kunci entitlement (kumpulan tertutup)
| Kunci | Tipe | Dipakai oleh |
|---|---|---|
| `max_users` | int | undangan/provisioning membership (iam) |
| `max_companies`, `max_branches`, `max_warehouses` | int | create/restore di `org` |
| `attachment_bytes` | int (byte) | kuota lampiran (menggantikan `attachment_tenant_quota_bytes`) |
| `audit_retention_days` | int | viewer audit + job pemangkas partisi (§8) |
| `import_max_rows` | int | parser import (imx) sebelum proses baris |
| `modules` | frozenset[str] | allowlist modul non-core (CORE-MOD-02) |

`None` = tanpa batas (hanya dipakai Enterprise). Batas per file `attachment_max_bytes` tetap konfigurasi global (batas
teknis, bukan komersial). Kuota DB (± 20 MB, PRD §12) **tidak** ditegakkan per tenant di fase ini — dipantau saja.

### 3. Penugasan paket per tenant: tabel global `tenant_plans` (tanpa RLS, runtime SELECT saja)
```
tenant_plans(tenant_id PK FK tenants, plan_code CHECK IN (...katalog), status CHECK IN
  ('trial','active','read_only','archived','purge_pending'), trial_ends_at, status_changed_at, purge_after,
  overrides JSONB NOT NULL DEFAULT '{}', version, updated_at, updated_by TEXT)
```
- Pola sama dengan `tenants` (ADR 0004: tabel global/platform tanpa BaseRecord/RLS): `REVOKE ALL` lalu `GRANT SELECT`
  ke `app_runtime`. Tanpa RLS karena baris ini **bukan data tenant** melainkan kontrak platform; isolasi baca dijamin
  karena service hanya membaca `WHERE tenant_id = require_tenant_id()`, dan isinya tidak rahasia bagi tenant itu sendiri.
  RLS tidak dipakai karena tidak melindungi dari hal yang penting di sini (penulisan), dan menambah kerumitan job
  platform lintas tenant. Penulisan: hanya role owner/platform (CLI `scripts/plan.py`, job siklus §7).
- **Signup (#26)**: `app_runtime` tidak boleh INSERT. Disediakan fungsi `SECURITY DEFINER platform_start_trial(tenant_id)`
  (milik owner, EXECUTE hanya untuk `app_runtime`, `search_path` dikunci) yang **hanya** menyisipkan baris `trial` dengan
  `trial_ends_at = now() + durasi` untuk tenant yang belum punya baris — tidak bisa memilih paket lain atau memperpanjang.
- `overrides`: subset kunci §2 (mis. tambahan user untuk satu pelanggan). Divalidasi saat dibaca; kunci tak dikenal
  diabaikan + log error; nilai salah tipe → pakai nilai katalog (tidak pernah lebih longgar dari paket).
- `tenants.status` tetap untuk suspensi platform (abuse/maintenance, di luar ADR ini); akses efektif = yang paling ketat.
- Migrasi mem-*backfill* tenant yang sudah ada (dev/staging/pilot) dengan paket pilihan PO (§Keputusan PO).

### 4. Satu API baca internal: `EntitlementService` (port `core/ports/entitlements.py`)
```python
class Entitlements(Protocol):
    async def current(self) -> TenantPlan            # plan_code, status, trial_ends_at, limits efektif
    async def limit(self, key: str) -> int | None
    async def ensure_capacity(self, key: str, *, adding: int = 1) -> None   # kuota hitungan & byte (§5)
    async def ensure_writable(self) -> None          # mode baca-saja (§6)
    async def allowed_modules(self) -> frozenset[str]
```
- **Cache request-scoped**: hasil `current()` disimpan di `session.info` (satu SELECT PK per request); tanpa cache lintas
  request/instance (serverless multi-instance; perubahan paket harus langsung berlaku). Tak ada TTL untuk dibatalkan.
- **Status efektif dihitung saat baca**: `status='trial'` dan `now() >= trial_ends_at` → diperlakukan `read_only` walau
  job §7 belum jalan (aman bila job terlambat).
- **Fail-closed**: baris tidak ada / `plan_code` tak dikenal / tanpa konteks tenant → `TenantPlan` "kosong": semua batas
  = 0, modul = core saja, status `read_only`; log `error` + metrik. Tidak ada default "tanpa batas".
- Pemanggil (semuanya lewat port, bukan baca tabel langsung):
  | Area | Titik panggil |
  |---|---|
  | Lampiran | `AttachmentService.request_upload`: `used_bytes()` tetap (aturan hitung & lock sama), pembanding diganti `limit("attachment_bytes")` |
  | Modul | `resolve_enabled` = core ∪ (baris `tenant_modules` aktif ∩ `allowed_modules()`); `set_enabled(enabled=True)` di luar allowlist → `plan.limit_exceeded` (`key="modules"`). Downgrade tidak menghapus baris/data; modul otomatis nonaktif (`require_module` → 404) dan kembali saat upgrade |
  | IAM | buat/undang/aktifkan ulang membership → `ensure_capacity("max_users")` |
  | Org | create & restore Company/Branch/Warehouse → `ensure_capacity("max_companies"/…)` lewat deklarasi model `__plan_quota__ = "max_companies"` yang dibaca hook create di repository dan `RecycleBinService.restore` (ADR 0013) |
  | Import | parser imx menghitung baris sebelum validasi → tolak bila > `limit("import_max_rows")` |
  | Audit | viewer memfilter `occurred_at >= now() - audit_retention_days`; job pemangkas (§8) |
  | Signup/onboarding | template industri & data contoh dipasang **di dalam** batas trial (mis. maksimal 1 company) |

### 5. Kuota hitungan: aman balapan, aturan hitung eksplisit
- `ensure_capacity` mengambil `pg_advisory_xact_lock(hashtextextended('plan-quota:<key>:<tenant>', 0))` (pola sama dengan
  `attachments-quota` dan `tenant_modules`), lalu `COUNT` di bawah RLS, lalu pemanggil INSERT dalam **transaksi yang
  sama**; lock lepas saat commit/rollback. Dua request paralel tidak bisa sama-sama lolos.
- Aturan hitung:
  - `max_users`: membership `status IN ('active','invited')` dan `deleted_at IS NULL`. `inactive` **tidak** dihitung
    (tenant bisa menonaktifkan user untuk membebaskan kursi); mengaktifkan ulang = menambah 1 → dicek.
  - `max_companies/branches/warehouses`: baris `deleted_at IS NULL`. Yang ada di Recycle Bin tidak dihitung, karena itu
    **restore wajib dicek** (meta-test: setiap model ber-`__plan_quota__` lewat hook create & restore).
  - `attachment_bytes`: aturan `used_bytes()` yang ada (`ready` + `pending` belum kedaluwarsa).
- Downgrade di bawah pemakaian saat ini **tidak** menghapus/menonaktifkan apa pun; hanya penambahan baru yang ditolak.

### 6. Galat seragam & mode baca-saja
- Batas terlampaui → **409** `plan.limit_exceeded`, `details = {key, limit, current}` (+ `module` untuk `modules`); pesan
  i18n id/en "Batas paket tercapai — upgrade paket atau kurangi pemakaian". Alasan 409: permintaannya valid, yang
  bertentangan adalah **keadaan** tenant saat ini, dan permintaan yang sama berhasil setelah keadaan berubah (hapus
  data/upgrade). 402 ditolak (tak terstandar, beberapa proxy/klien memperlakukannya khusus, dan bukan selalu soal bayar
  — mis. override); 422 menyiratkan payload harus diperbaiki; 403 bercampur dengan galat permission (ADR 0008).
  `attachment.quota_exceeded` (422) diganti `plan.limit_exceeded` (`key="attachment_bytes"`); web menangani kode lama
  selama satu rilis.
- **Baca-saja** (`read_only`/`archived`/fail-closed) → **403** `plan.read_only` (bukan masalah keadaan data, melainkan
  hak tulis tenant dicabut; kode berbeda dari `iam.*` agar web menampilkan banner upgrade, bukan "akses ditolak").
- Penegakan: di dependency yang menetapkan konteks tenant (`require_permission`, ADR 0008), untuk metode tak aman
  (POST/PUT/PATCH/DELETE) → `ensure_writable()`. Fail-closed untuk rute baru; pengecualian eksplisit lewat penanda
  `allow_when_read_only` + meta-test daftar putih. Yang tetap boleh: login/refresh/logout/MFA (tanpa konteks tenant),
  semua GET, **export** (POST export ditandai), preferensi profil sendiri, halaman paket/pemakaian. `archived`: hanya
  login, halaman paket, dan export. Job/worker yang dipicu tenant juga dicek saat enqueue (bukan job sistem).
- Defense in depth: repository write tidak dicek ulang (biaya); konsistensi dijamin meta-test rute.

### 7. Siklus hidup (PRD §12)
`trial` → (trial_ends_at) `read_only` → (+30 hari) `archived` (tawaran ekspor) → `purge_pending` → purge (runbook,
manual + konfirmasi platform; di luar ADR ini). Upgrade dari `trial`/`read_only`/`archived` → `active`. Job harian
`plans.lifecycle` (role owner, `pg_try_advisory_xact_lock`, idempoten) memajukan status, mengisi `status_changed_at`/
`purge_after`, dan mengantre pengingat H-3 & H-1 lewat notifikasi/email outbox (ADR 0017) ke admin tenant.

### 8. Retensi audit per paket
Partisi bulanan dipakai bersama semua tenant (ADR 0010 §2), jadi retensi dipisah dua lapis:
- **Visibilitas** (per tenant): viewer/API audit memfilter ke `audit_retention_days` paket. Upgrade langsung
  memperlihatkan riwayat yang masih tersimpan.
- **Penyimpanan fisik**: job `audit.prune_partitions` (role owner; `app_runtime` tidak punya DELETE/DROP pada audit)
  melakukan `DETACH` + `DROP` partisi yang seluruhnya lebih tua dari `max(audit_retention_days)` paket yang sedang dipakai
  tenant mana pun, dan tidak pernah di bawah batas minimum hukum (PO). Penghapusan per tenant (`DELETE` per tenant pada
  partisi) **tidak** dilakukan di fase ini; dicatat sebagai biaya penyimpanan (lihat Konsekuensi).
- Job yang sama membuat partisi bulan berikutnya (menutup catatan ADR 0010 Konsekuensi).

### 9. Keamanan
- Tenant tidak bisa mengubah paketnya: tabel `tenant_plans` SELECT-only untuk runtime; satu-satunya jalur tulis runtime
  adalah `platform_start_trial` yang hanya bisa membuat trial baru. Uji: `app_runtime` gagal UPDATE/INSERT/DELETE.
- Override & perubahan paket lewat CLI owner menulis baris `audit_log` tenant (aksi `plan_change`, aktor `platform:<op>`,
  before/after) — CHECK aksi audit diperluas di migrasi.
- `GET /tenant/plan` (permission `core.plan.view`) hanya mengembalikan paket, status, tanggal, batas & pemakaian tenant
  sendiri; `overrides` mentah tidak diekspos.
- Platform Admin console (PRD §12) di luar cakupan; ADR ini hanya menyediakan data & CLI.

## Alternatif yang ditolak
- **Katalog di tabel DB yang bisa diedit** (admin UI): fleksibel tanpa deploy, tetapi butuh role tulis platform,
  validasi runtime, dan riwayat perubahan sendiri; perubahan angka komersial jarang dan pantas di-review. Ditolak untuk P1.
- **Katalog di tabel ber-RLS / per tenant**: katalog bukan data tenant; RLS tidak mencegah penulisan oleh runtime.
- **Lifecycle di `tenants.status`**: mencampur suspensi platform dengan status langganan; tanggal trial tetap butuh kolom
  baru → tabel terpisah lebih bersih.
- **Feature-flag/konfigurasi env per tenant**: tidak ter-audit, tidak skala, rawan drift antar instance.
- **Cek kuota tanpa lock / dengan CHECK trigger COUNT**: tanpa lock bocor saat paralel; trigger menyembunyikan logika dan
  sulit menghasilkan galat Problem Details yang seragam.
- **Cache lintas request (memori/Redis)**: tidak konsisten antar instance serverless; satu SELECT PK cukup murah.
- **402 Payment Required**: lihat §6.
- **Retensi per tenant dengan DELETE berkala**: melemahkan sifat append-only dan mahal; ditunda sampai ada kebutuhan biaya.

## Konsekuensi
- Satu titik keputusan untuk semua "sesuai paket"; area baru cukup menambah kunci di §2 + meta-test.
- Setiap request ber-tenant menambah satu SELECT PK (`tenant_plans`); write ber-kuota menambah satu advisory lock + COUNT.
- Fail-closed berarti tenant tanpa baris langsung baca-saja: migrasi backfill **wajib** sebelum deploy enforcement.
- Mengubah angka paket butuh deploy; override per tenant menutup kebutuhan mendesak.
- Data audit tenant paket pendek tersimpan fisik selama retensi terpanjang yang dipakai (biaya Neon; dipantau).
- `attachment_tenant_quota_bytes` dihapus dari `Settings`; kode galat `attachment.quota_exceeded` dipensiunkan.
- Kontrak web: banner trial/baca-saja, penanganan 409 `plan.limit_exceeded` & 403 `plan.read_only`, halaman pemakaian.

## Tugas lanjutan
1. [dba, M] Migrasi `tenant_plans` + grant + `platform_start_trial` + backfill + perluasan CHECK aksi audit; katalog,
   port & `EntitlementService` + meta-test katalog & uji hak `app_runtime`.
2. [backend, S] Galat `plan.limit_exceeded`/`plan.read_only` + i18n; `GET /tenant/plan` (batas + pemakaian).
3. [backend, S] Lampiran: kuota dari entitlement, pensiunkan konfigurasi & kode galat lama.
4. [backend, S] Modul: allowlist paket di `resolve_enabled`/`set_enabled` + uji downgrade/upgrade.
5. [backend, M] Kuota hitungan: `ensure_capacity` + `__plan_quota__` di org (create & restore) dan iam (membership).
6. [backend, M] Mode baca-saja di `require_permission` + penanda `allow_when_read_only` + meta-test rute.
7. [backend, M] Job `plans.lifecycle` (transisi, pengingat H-3/H-1) + CLI `scripts/plan.py` (assign/override, ter-audit).
8. [dba, M] Job `audit.prune_partitions` (+ buat partisi bulan depan) + filter retensi di viewer audit + runbook.
9. [backend, S] imx: `import_max_rows` ✅ (#13 bagian B2a; ADR 0015 bagian B2: `min(batas paket, 10.000)` baris).
10. [frontend, M] Halaman "Paket & pemakaian", banner trial/baca-saja, penanganan galat paket.
11. [backend, S] Signup (#26) memanggil `platform_start_trial` dan memasang template dalam batas trial.

## Keputusan PO (25 Des 2026, chat — semua rekomendasi diterima)
1. **Angka paket Trial:** 14 hari (diubah jadi **30 hari**, Keputusan 11), 5 user, 1 company, 2 branch, 2 gudang, 200 MB lampiran (PRD §12), import 1.000 baris,
   modul = modul Fase 2 inti. Starter/Business/Enterprise: TBD (Enterprise `None` = tanpa batas).
2. **Backfill tenant yang sudah ada:** paket `business`, status `active` (wajib sebelum penegakan mana pun dirilis).
3. **Retensi audit Trial (visibilitas):** 90 hari.
4. **Minimum penyimpanan fisik audit (semua paket):** 1 tahun — job §8 tidak pernah men-*drop* partisi < 1 tahun.
   Ditinjau ulang sebelum modul Akuntansi rilis (kewajiban simpan dokumen pajak/keuangan ± 10 tahun).
5. **Mode baca-saja:** login, baca (GET), export, ditambah ubah profil sendiri, ganti password/MFA, dan halaman
   paket/upgrade (semua lewat penanda `allow_when_read_only`). Tidak ada tulis data bisnis, termasuk approval tertunda.
   Tambahan PO 27 Des 2026 (#259): menonaktifkan member juga boleh.
6. **Arsip & purge:** arsip 30 hari setelah baca-saja, lalu purge dengan **konfirmasi manual** tim platform.
7. **User nonaktif (suspend) tidak dihitung** dalam `max_users`; hanya member aktif.

## Keputusan PO (26 Des 2026, chat — semua rekomendasi diterima)
8. **Angka Starter & Business disetujui** sesuai `app/core/plans/catalog.py`: Starter 10 user, 1 company, 5 cabang,
   5 gudang, 2 GiB lampiran, audit 180 hari, import 5.000 baris; Business 50 user, 5 company, 20 cabang, 20 gudang,
   10 GiB, 365 hari, 10.000 baris. Perubahan berikutnya tetap lewat PR.
9. **Paket default tenant hasil provisioning = trial.** `provision_tenant` memanggil `platform_start_trial` di transaksi
   yang sama (sejak tugas 5: sebelum membership Owner, agar kursi Owner dihitung), jadi setiap tenant baru langsung
   punya baris `tenant_plans` dan tidak
   jatuh ke fail-closed saat penegakan aktif. Tenant pilot buatan platform dipindah ke paket lain lewat `scripts/plan.py`.
10. **Role Admin template tenant lama disamakan dengan template saat ini** (migrasi `0020`): izin template Admin
    (`*.*.*` tanpa `*.*.purge`) yang belum dimiliki ditambahkan, termasuk `core.plan.view`. Konsekuensi yang diterima:
    izin yang sengaja dicabut tenant dari role Admin ikut kembali (tenant produksi saat ini masih dev/pilot).
    Daftar izin dibekukan di migrasi; izin yang ditambahkan kemudian butuh migrasi sinkronisasi baru.
11. **Durasi trial 30 hari** (menggantikan 14 hari di Keputusan 1). Katalog `trial_days = 30` dan migrasi `0021`
    mengganti `platform_start_trial` (`CREATE OR REPLACE`, hak & `SECURITY DEFINER` tetap; downgrade kembali ke 14 hari).
    Baris trial yang sudah ada tidak diperpanjang (produksi belum punya baris trial).
12. **Modul baru tersedia untuk semua paket, termasuk Trial** (PO 29 Des 2026). Katalog memberi setiap paket semua modul
    non-core; meta-test menjaganya. Modul khusus paket tertentu butuh keputusan PO baru.

## Catatan implementasi (tugas lanjutan 1, #167)
- `tenant_plans` berkunci `tenant_id` tanpa RLS: meta-test RLS/FK (`test_rls_meta.py`, `tests/fk_meta.py`)
  mengecualikannya secara eksplisit dengan syarat PK persis `(tenant_id)` + FK ke `tenants`.
- CHECK tambahan: `status <> 'trial' OR trial_ends_at IS NOT NULL`, `version >= 1`.
- `platform_start_trial` mengembalikan `boolean` (true = baris dibuat); tenant tak ada → galat `foreign_key_violation`.
- Override batas hanya bilangan bulat ≥ 0 (`null`/"tanpa batas" lewat override ditolak → nilai katalog);
  `modules` = daftar string.
- Port baru memuat `current`/`limit`/`allowed_modules`; `ensure_capacity`/`ensure_writable` ditambahkan bersama
  penegakannya (tugas 5 & 6). Belum ada modul non-core terdaftar, jadi allowlist semua paket masih kosong
  (meta-test memaksa semua paket = semua modul non-core, Keputusan 12).
- Hasil review #168: `platform_start_trial` hanya melayani tenant konteks (`app.tenant_id` = argumen) berstatus
  `active` (signup #26 wajib mengikat konteks dulu); cache `current()` berumur satu transaksi (dibuang saat
  commit/rollback); override `modules` disaring ke modul non-core terdaftar.

## Catatan implementasi (CLI platform, #176)
- `scripts/plan.py` (`show`/`assign`/`override`) dengan logika di `app/modules/plans/admin.py`; kredensial owner dari env
  migrasi; dry-run kecuali `--apply`. Runbook: `docs/runbooks/tenant-plan.md`.
- `audit_log.actor_user_id` bertipe UUID user, jadi aktor `platform:<operator>` (§9) disimpan di `details.actor`
  (`actor_user_id` NULL, `source = system`) dan di `tenant_plans.updated_by`.
- Antar-CLI diserialkan dengan advisory lock `tenant-plan:<tenant>` + `FOR UPDATE`; baris yang muncul bersamaan dari
  `platform_start_trial` membuat perintah gagal (ulangi), tidak ditimpa.
- Job `plans.lifecycle` (§7) belum termasuk; default paket tenant baru tidak diubah.

## Catatan implementasi (tugas 3, kuota lampiran)
- `AttachmentService.request_upload` membaca `limit("attachment_bytes")` lewat port `Entitlements` (default
  `EntitlementService`, bisa disuntik). `None` = tanpa batas: pemakaian tidak dihitung, tetapi kunci kuota
  `attachments-quota:<tenant>` tetap diambil.
- Batas dibaca (dan di-cache per transaksi) sebelum kunci. Bila operator menurunkan paket saat unggahan sedang berjalan,
  pemakaian bisa melewati batas baru satu kali, paling banyak sejumlah unggahan yang sedang berjalan ×
  `attachment_max_bytes`. Ini diterima (sejalan dengan §5: downgrade tidak menghapus apa pun).
- `details.limit`/`current` terlihat oleh setiap pengunggah (pemakaian agregat seluruh tenant), tidak hanya pemegang
  `core.plan.view`. Ini bentuk galat §6 yang sudah disetujui.
- Terlampaui → 409 `plan.limit_exceeded`, `details = {key: "attachment_bytes", limit, current}` dengan `current` =
  pemakaian sebelum unggahan ini. Tenant tanpa baris paket → fail-closed (batas 0).
- `Settings.attachment_tenant_quota_bytes` dan `attachment.quota_exceeded` dihapus dari backend. Kunci i18n web
  `errors.attachment.quota_exceeded` dipertahankan satu rilis (§6).

## Catatan implementasi (tugas 4, #210)
- `resolve_enabled` menerima `allowed` (wajib): core ∪ (baris aktif ∩ `allowed_modules()`), lalu penutupan dependensi.
  Semua konsumen lewat `ModuleService` (menu, `require_module`, konfigurasi modul, meta, recycle bin).
- Menyalakan (level tenant maupun company) di luar allowlist → `plan.limit_exceeded`; `limit` = ukuran allowlist,
  `current` = modul non-core aktif di level tenant. Menonaktifkan selalu boleh; baris tak pernah diubah oleh downgrade.

## Catatan implementasi (tugas 5, kuota hitungan)
- `app/framework/plan_quota.py`: `ensure_capacity(key, count=...)` membaca batas lewat port `Entitlements`, selalu
  mengambil kunci `plan-quota:<key>:<tenant>` (juga untuk batas `None`), lalu bila ada batas menghitung dan menolak
  `current + 1 > limit` → 409 `plan.limit_exceeded`.
- Model ber-`__plan_quota__` (`companies` → `max_companies`, `branches` → `max_branches`, `warehouses` →
  `max_warehouses`) dicek otomatis di `TenantRepository.create` (setelah validasi & scope tulis) dan di restore Recycle
  Bin (`_restore_tree`, termasuk anak sebatch). Hitungan = baris tenant `deleted_at IS NULL`, tanpa filter scope atau
  company pengguna. Meta-test `test_quota_models_declare_known_limit_keys`.
- Kursi `max_users`: `create_membership` dan `set_member_status(... "active")` dari status lain memanggil
  `ensure_capacity("max_users")` setelah guard IAM dan kunci `iam_authz` (urutan kunci: authz → plan-quota).
  Hitungan = `count_active_members`.
- `provision_tenant` kini memasang trial SEBELUM membership Owner, jadi kursi Owner masuk batas trial.
- Hanya benar di READ COMMITTED (COUNT sesudah kunci melihat commit lain); isolasi lain → `RuntimeError` (fail closed).
  Tanpa `lock_timeout` dari pemanggil, tunggu kunci dibatasi 3 detik (55P03 → 409).
- Bila kelak satu transaksi mengambil beberapa kunci kuota (restore campuran, template onboarding), ambil dengan
  urutan tetap companies → branches → warehouses → users agar tidak deadlock.
- Penegakan: hook create/restore + panggilan eksplisit di IAM, ditambah guard `before_flush` sebagai lapis kedua
  (#217, lihat catatan di bawah).
- Fixture test memakai paket tanpa batas (`tests/integration/conftest.py::unlimited_plan`); kuota diuji di
  `tests/integration/test_plan_quota.py`.

## Catatan implementasi (tugas 6, mode baca-saja)
- Ditegakkan di dependency akses tenant (`require_permission` setelah cek izin, dan `require_member`) lewat
  `_enforce_plan_mode` di `app/modules/iam/access.py`, dari status efektif `EntitlementService.current()`. Port tidak
  mendapat metode `ensure_writable` terpisah: satu titik penegakan, cache per transaksi yang sama.
- `trial`/`active` → bebas. `read_only` (termasuk trial habis dan fail-closed tanpa paket) → hanya GET/HEAD/OPTIONS,
  kecuali endpoint bertanda `allow_when_read_only`. `archived`/`purge_pending` → hanya endpoint bertanda
  `allow_when_archived`, semua metode lain (termasuk GET) → 403 `plan.read_only`.
- Penanda dibaca dari endpoint rute yang cocok (`request.scope["route"]`), jadi rute baru tanpa penanda fail-closed.
  Daftar putih bernalasan dijaga `backend/tests/test_plan_mode_meta.py`:
  - `allow_when_read_only`: status baca notifikasi (`read-all`, `{id}/read`), preferensi dan jam tenang notifikasi, serta
    menonaktifkan member (`POST /iam/members/{id}/suspend`, #259). Yang terakhir hanya mencabut akses: tanpa ini akses baca
    mantan karyawan tidak bisa dihentikan sampai tenant membayar. Mengaktifkan ulang dan mengubah role/scope tetap ditolak.
    Konsekuensi yang diterima: member yang dinonaktifkan saat baca-saja (termasuk karena salah klik, atau admin oleh admin
    setara) baru bisa diaktifkan lagi setelah paket aktif. UI wajib meminta konfirmasi yang menyebut hal ini. Tenant tidak
    bisa terkunci total: Owner aktif terakhir tidak dapat dinonaktifkan.
  - `allow_when_archived`: `GET /tenant/plan` dan ekspor daftar org (`GET /org/{companies,branches,warehouses}/export`); ekspor modul hasil generate; daftar ekspor `GET /meta/exports`
    (ADR 0015 B1).
- Rute tanpa tenant (login, refresh, logout, MFA, `/auth/me`, sesi, `switch-tenant`) tidak terpengaruh. Rute export
  baru: tandai `allow_when_archived` dan tambahkan ke daftar putih.
- Izin dicek sebelum status paket: pemanggil tanpa izin tetap mendapat `permission.denied`.
- Job/worker yang dipicu tenant hanya bisa diantre dari rute tulis, jadi ikut tertutup. Job sistem tidak dicek.
- Meta-test juga memastikan setiap dependency bertanda `permission`/`member` memanggil `_enforce_plan_mode`, rute
  non-tenant bermetode tak aman tercantum di daftar putih bernalasan, dan setiap status katalog terklasifikasi.
- Batasan yang diterima: handler GET dianggap tanpa efek tulis (`get_session` tidak auto-commit), belum dijaga guard
  flush. Satu-satunya GET yang `commit` adalah ekspor, hanya untuk event auditnya. URL unggah presigned yang terbit
  sebelum transisi tetap berlaku sampai TTL, tetapi `confirm` diblokir dan objeknya dibersihkan GC.

## Catatan implementasi (tugas 8A, #207)
- Viewer audit (`/audit/events`, `/audit/records/...`): `retention_cutoff` membaca `limit("audit_retention_days")`
  lewat port `Entitlements`; `AuditService.search/history` mewajibkan `visible_since` (batas bawah `occurred_at`).
- `date_from` yang lebih tua dipotong diam-diam (bukan 422); kursor hanya batas atas. Retensi 0 → tak ada yang terlihat.
- Jam aplikasi (`datetime.now(UTC)`), tanpa cache lintas transaksi. Job pemangkas partisi (§8) belum termasuk.

## Catatan implementasi (tugas 10B, #222)
- Banner shell `web/src/plan/PlanBanner.tsx`: trial ≤ 7 hari dan baca-saja/arsip. `GET /tenant/plan` hanya diminta bila menu
  server memuat `/settings/plan` (pemegang `core.plan.view`), atau saat permintaan baca ditolak `plan.read_only` (tenant arsip:
  menu ikut ditolak). Pengguna lain mendapat banner tanpa angka/tautan dari penolakan itu sendiri.
- Penolakan dicatat klien API bersama tenant pemilik token; hanya di memori, dibuang saat keluar, ganti tenant, atau paket terbaca pulih.
- `useErrorMessage` merinci `plan.limit_exceeded` dari `details`; `isForbidden` web tidak mencakup `plan.read_only`.

## Catatan implementasi (#217, guard flush kuota)
- Setiap `ensure_capacity(key, adding=n)` yang lolos (juga batas `None`) memberi jatah `n` untuk `key` di
  `session.info`. Jatah yang belum terpakai ikut dihitung pada cek berikutnya (`current + jatah + adding > limit`).
  Jatah dibuang di akhir transaksi terluar dan saat rollback. Rollback savepoint memulihkan salinan jatah saat
  savepoint dibuka: jatah dari cek di dalamnya hilang (kunci advisory-nya ikut lepas), jatah induk tetap. Rollback
  subtransaksi flush yang gagal tidak mengubah jatah.
- Listener `before_flush` (`app/framework/plan_quota.py`) memakai satu jatah untuk setiap baris yang mulai memakai
  kuota: baris baru, restore (`deleted_at` → NULL), atau perubahan kolom yang membuatnya terhitung. Jatah kurang →
  `PlanQuotaNotChecked` (galat program/500, fail closed). Nilai yang tidak diketahui (kolom tidak termuat, ekspresi
  SQL seperti `sa.null()`/`func.now()`) diganti `None`, yang selalu dihitung; nilai lama yang tak diketahui dianggap
  belum terhitung.
- Listener `do_orm_execute`: INSERT ORM ke model ber-kuota selalu ditolak (tambah lewat repository/flush), UPDATE ORM
  ditolak bila SET-nya bisa membuat baris terhitung (`deleted_at` → NULL/ekspresi, status member → `active`), termasuk
  SET dari parameter eksekusi (`execute(update(M), {"status": ...})`). UPDATE yang mengurangi pemakaian (soft delete
  dengan nilai waktu, suspend) tetap boleh.
- Aturan per model: `__plan_quota__` → hitung bila `deleted_at IS NULL`; kursi member memakai
  `Membership.__plan_quota_guard__` (`deleted_at IS NULL` dan status `active`/`invited`; status kosong pada baris baru =
  default `active`). Suspend dan soft delete tidak butuh jatah.
- Belum ada jalur yang sengaja melewati kuota, jadi belum ada penanda bypass. Job/skrip platform yang kelak butuh
  wajib menambah penanda eksplisit lewat review security, bukan menulis tanpa cek.
- `bulk_save_objects`/`bulk_*_mappings` melewati kedua listener, jadi dilarang di seluruh `backend/app` (termasuk
  `framework/`) oleh `scripts/check_orm_banned_apis.py`. DML Core pada `Table` sudah ditolak filter tenant (ADR 0004). Yang tersisa
  hanya SQL mentah `text()`, yang wajib memanggil `ensure_capacity` sendiri.

## Catatan implementasi (tugas 7, siklus hidup)
- `app/modules/plans/lifecycle.py`, dijalankan `scripts/plan.py lifecycle [--apply]` dengan kredensial owner. Kunci per
  tenant dan pengecekan `version` + syarat jatuh tempo memakai jalur `assign`/`override`, jadi tidak ada kunci global:
  dua run paralel aman dan upgrade yang terjadi di tengah run menang. Waktu acuan = jam database. Audit: `plan_change`, aktor `platform:lifecycle`.
- 30 hari menuju arsip dihitung dari `status_changed_at` (saat `read_only` tersimpan), bukan dari `trial_ends_at`. Run
  yang terlambat memperpanjang masa baca-saja, tidak memperpendeknya.
- Hanya `plan_code = 'trial'` yang diarsipkan otomatis. `purge_after` **tidak** diisi job: purge menunggu konfirmasi
  manual (Keputusan 6), sehingga tanggal otomatis akan menyesatkan.
- Mengganti paket saat `read_only` ikut memperbarui `status_changed_at`, supaya hitungan 30 hari dimulai dari paket itu.
- Pengingat = job tenant `plans.trial_reminder` dengan kunci idempotensi `<trial_ends_at>:<n>`; handler memeriksa ulang
  tenggat dan H-n sebelum mengirim, dan email memakai `dedupe_key` agar ulangan job tidak mengirim dua kali. Penerima = member aktif ber-`core.plan.view` (`iam.members_with_permission`).
- Penjadwalan harian belum ada: butuh kredensial owner di pemicu terjadwal (gerbang PO, secret baru).
