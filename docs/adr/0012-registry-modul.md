# ADR 0012 — Registry modul (manifest) & menu dinamis (bagian A)

**Status:** Diusulkan · **Kebutuhan:** CORE-MOD-01..03 (PRD §7.3, §6.3) · **Issue:** #8

## Konteks
Modul perlu dideklarasikan secara terpusat (nama, ikon, dependensi, menu, permission) agar menu dibangun
dinamis (modul aktif ∩ permission user) dan modul bisa diaktifkan per tenant/company tanpa DDL.

## Keputusan
1. **Manifest** (`app/core/modules/manifest.py`): dataclass beku `ModuleManifest` (`key`, `name`, `version`,
   `icon`, `depends_on`, `core`, `permissions` = path modul `permissions.py`, `menu`, `report_datasets`,
   `dashboard_widgets` — dua terakhir placeholder) dan `MenuItem` (`key` unik global, `label` kunci i18n,
   `order`, `route`, `permission`, `children`). Daun wajib `route` + `permission` aksi `view`; grup hanya
   `children`. Tiap modul punya `modules/<m>/manifest.py`; `modules/registry.py` mengumpulkan manifest,
   mengimpor `permissions.py`-nya (perilaku registry permission tidak berubah), lalu membangun `module_registry`.
2. **Validasi saat startup** (`ModuleRegistry`, dipanggil saat impor `app.main` → fail fast): dependensi hilang,
   siklus (jalur dilaporkan, mis. `a -> b -> a`), key duplikat, permission menu tak terdaftar/bukan `view`,
   modul core bergantung pada non-core. Semua temuan dikumpulkan dalam satu `ManifestError`.
   Tersedia `topological_order()` (dependensi lebih dulu, stabil). Modul bawaan (auth, org, iam, audit,
   numbering, enablement) semuanya `core`.
3. **Aktivasi sebagai data** (`tenant_modules`, migrasi 0011; BaseRecord, RLS FORCE, FK komposit tenant ke
   `companies`, unik `(tenant, module_key, company)` NULLS NOT DISTINCT parsial `deleted_at IS NULL`).
   `company_id` NULL = baris level tenant. Resolusi: core selalu aktif; selain itu baris tenant harus `enabled`
   (**default nonaktif** tanpa baris — fail-closed, sesuai model paket: modul dinyalakan eksplisit); baris
   company hanya bisa menonaktifkan (baris `enabled=true` di company = membatalkan nonaktif, dan hanya boleh
   bila tenant aktif). Mengaktifkan butuh dependensi aktif (pada scope yang sama: tenant atau company efektif);
   menonaktifkan ditolak bila modul aktif lain bergantung padanya; core tak bisa diubah. Perubahan diserialisasi
   per tenant (`pg_advisory_xact_lock`) dan diaudit otomatis oleh BaseRecord. Grants `app_runtime`: SELECT,
   INSERT, UPDATE (tanpa DELETE), dicabut ulang idempoten di `infra/sql/app_runtime.sql`.
4. **Service & penjaga**: `ModuleService.enabled_modules(company_id)`, `set_enabled(...)`, `menu_for(permissions,
   company_id)` (modul aktif ∩ item ber-permission `view` yang dimiliki; grup kosong dibuang; urut `order`, lalu
   `key`). `require_module("key")` → 404 bila modul nonaktif atau tanpa konteks tenant (fail-closed); wajib
   dipasang **setelah** `require_permission` (yang menetapkan konteks). Meta-test: setiap rute milik paket
   `app.modules.<key>` dari modul non-core wajib memakai `require_module(<key>)` dengan urutan benar (aktif
   otomatis begitu rute pertama modul non-core ada). Permission baru: `core.modules.view`, `core.modules.configure`.

**Penguatan (security round 1):** (a) *Fail-closed tanpa company*: `require_permission` default
`company="optional"`, sehingga `require_module` memakai `strict_unscoped` — tanpa `X-Company-Id`, modul yang
dinonaktifkan di company mana pun pada tenant dianggap nonaktif (404); rute yang butuh modul tsb tanpa
company harus memilih company. (b) *Penutupan dependensi saat baca*: modul yang dependensinya tak efektif
aktif pada tenant/company itu ikut nonaktif (transitif). (c) `set_enabled` mewajibkan argumen `permissions`
memuat `core.modules.configure` dan memeriksa `company_id` terhadap `DataScope` konteks (defense in depth;
controller tetap memakai `require_permission` di bagian B). (d) Kepemilikan rute di meta-test: paket
`app.modules.<key>.` ATAU tag rute `module:<key>` — router modul non-core yang dipasang dari luar paketnya
wajib diberi tag tersebut.

## Konsekuensi
Menambah modul = satu `manifest.py` + satu baris di `MANIFESTS`. Baris `tenant_modules` untuk key yang sudah tak
terdaftar diabaikan. Konvensi: `manifest.key` = nama paket `app.modules.<key>`.

## Ditunda
Command palette
(CORE-MOD-04), personalisasi menu (CORE-MOD-05), pemetaan paket/langganan → modul (`source='plan'` sudah
tersedia), dataset laporan & widget dashboard (hanya placeholder), cache hasil resolusi.

## Alternatif
Tabel per-modul untuk flag (ditolak: DDL per modul); default aktif (ditolak: modul berbayar bocor);
company boleh mengaktifkan melampaui tenant (ditolak: melanggar batas paket).

## Addendum B — API HTTP (`/api/v1/modules`, `modules/enablement/controllers.py`)
| Endpoint | Akses | Isi |
|---|---|---|
| `GET /modules/menu` | keanggotaan tenant aktif (`require_member`, penanda `member` (wajib lewat `_load_grant`); tanpa kode permission) | pohon `MenuNode` (`key,label,module,icon,order,route,children`, sama dengan `web/src/shell/menu.ts`) |
| `GET /modules` | `core.modules.view` | modul terdaftar (urut topologis): `enabled` (tenant), `company_enabled` (null tanpa `X-Company-Id`) |
| `PUT /modules/{module_code}/enabled` | `core.modules.configure` | body `{enabled, company_id?}` → `set_enabled`; respons = `ModuleRead` terbaru |

Aturan fail-closed: (1) menu memakai `strict_unscoped=True` seperti `require_module` — tanpa `X-Company-Id`, modul
yang dinonaktifkan di company mana pun disembunyikan; dengan company, hanya override company itu yang berlaku.
(2) Menu = modul aktif ∩ item ber-permission `view` milik user; anggota tanpa permission mendapat `[]`.
(3) Kode modul tak terdaftar → 404 `module.unknown`; core → 409; pelanggaran dependensi/pemakaian → 409
(`module.dependency_missing`/`module.in_use`/`module.tenant_required`, kode & status dari bagian A);
Scope penulisan: level tenant (tanpa `company_id`) wajib `scope_all` (403 `scope.denied`); level company wajib
`company_id` ∈ `full_companies` (scope cabang/gudang saja tidak cukup). Company tak ada / terhapus / di luar
scope → 403 `company.access_denied` yang identik (tanpa oracle, tanpa 422 FK). `company_id` body harus sama
dengan `X-Company-Id` aktif bila ada (`match_active_company`, 422); header asing → 403.
(4) Audit otomatis oleh BaseRecord (`tenant_modules`); no-op idempoten tidak menulis audit. (5) Isolasi tenant:
RLS + harness (`GET /modules`, `PUT`); `GET /modules/menu` dikecualikan dari harness mode tenant (tak ada
permission untuk ditolak) dan diuji di `tests/integration/test_modules_api.py`. Registry diinjeksi lewat
`get_module_registry` agar test bisa memakai modul non-core.
