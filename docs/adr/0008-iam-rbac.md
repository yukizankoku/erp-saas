# 0008 — IAM: keanggotaan tenant, role, permission & scope data

**Status:** Diusulkan (2 Des 2026) — perubahan model otorisasi = gerbang PO + review `security` ·
**Rujukan:** issue #6 (P1-05), PRD §7.2 (CORE-IAM-01, -03, -04, -05, -07), §6.8, ADR 0004 (§2, §4a, §5, §7, §7a),
ADR 0006 (§1, §3, §7, §8), issue #3 bagian B (API org & pindah tenant)

## Konteks
ADR 0006 menyediakan identitas global (`users`) dan `get_current_principal`, tetapi belum ada keanggotaan user ↔ tenant,
access token belum membawa tenant, dan belum ada otorisasi. PRD §6.8 menetapkan urutan autentikasi → tenant → permission.
Keputusan PO (Des 2026): **tenant dikunci di access token** (dipilih saat login / endpoint pindah tenant menerbitkan token
baru setelah cek keanggotaan); **company aktif lewat header `X-Company-Id`**, divalidasi terhadap akses user setiap
request. Issue berukuran L sehingga dibagi dua bagian (lihat akhir dokumen).

## Keputusan
### 1. Modul & lokasi kode
- Modul baru `app/modules/iam/` (`models.py`, `permissions.py`, `templates.py`, `services.py`, `access.py`,
  `provisioning.py`). Dependensi: `iam → auth, org`; modul bisnis hanya mengimpor `app.modules.iam.access`
  (`require_permission`, `AccessContext`) dan registry permission. `org` **tidak** mengimpor `iam` (hindari siklus).
- Registry & tipe scope murni (tanpa SQLAlchemy): `app/core/iam/registry.py`, `app/core/tenancy/scope.py` (`DataScope`).
  Penyusun kriteria SQL scope: `app/framework/scope.py`.

### 2. Tabel (migrasi `0006`, `down_revision = "0005"`; rantai linear `0004 → 0007 → 0005 → 0006`)
Semua tabel di bawah = `BaseRecord` + `enable_tenant_rls()` (RLS + FORCE, ADR 0004 §5), FK antar-tabel bisnis
komposit lewat `tenant_fk()` (ADR 0004 §4a), unique parsial `WHERE deleted_at IS NULL`. Hapus = soft delete. Hak
`app_runtime` = SELECT, INSERT, UPDATE; DELETE bawaan `ALTER DEFAULT PRIVILEGES` dicabut (migrasi `0033`, #408).

| Tabel | Kolom (selain kolom BaseRecord) | Constraint / indeks |
|---|---|---|
| `iam_memberships` | `user_id` UUID NOT NULL → `users.id` (FK satu kolom ke tabel global, `ON DELETE RESTRICT`); `status` VARCHAR(16) NOT NULL default `'active'`; `scope_all` BOOLEAN NOT NULL default `false` | FK `(tenant_id) → tenants.id RESTRICT`; CHECK `status IN ('active','inactive')` (bagian B menambah `'invited'`); UNIQUE parsial `(tenant_id, user_id)` |
| `iam_roles` | `name` VARCHAR(100) NOT NULL; `description` TEXT default `''`; `template_key` VARCHAR(32) NULL; `grants_all` BOOLEAN NOT NULL default `false`; `permissions` `TEXT[]` NOT NULL default `'{}'` | FK `(tenant_id) → tenants.id`; UNIQUE parsial `(tenant_id, lower(name))`; UNIQUE parsial `(tenant_id, template_key) WHERE template_key IS NOT NULL AND deleted_at IS NULL`; CHECK `NOT grants_all OR template_key = 'owner'`; CHECK `cardinality(permissions) <= 2000` |
| `iam_membership_roles` | `membership_id`, `role_id` (`tenant_fk_column()`) | `tenant_fk("iam_memberships", …, CASCADE)`, `tenant_fk("iam_roles", …, RESTRICT)`; UNIQUE parsial `(tenant_id, membership_id, role_id)`; indeks `(tenant_id, role_id)` |
| `iam_membership_scopes` | `membership_id`, `company_id` NOT NULL, `branch_id` NULL, `warehouse_id` NULL | `tenant_fk` ke `iam_memberships` (CASCADE) & `companies` (RESTRICT); FK 3 kolom `(tenant_id, company_id, branch_id) → branches(tenant_id, company_id, id)`; FK 3 kolom `(tenant_id, company_id, warehouse_id) → warehouses(tenant_id, company_id, id)` (migrasi menambah `UNIQUE (tenant_id, company_id, id)` di `warehouses`, sama seperti `branches`); CHECK `branch_id IS NULL OR warehouse_id IS NULL`; UNIQUE parsial `NULLS NOT DISTINCT (tenant_id, membership_id, company_id, branch_id, warehouse_id)` (PG ≥ 15; CI = 17) |

- Permission role disimpan sebagai **array kode** di `iam_roles.permissions` (bukan tabel join): satu baris per role,
  diff audit sederhana, resolusi = satu `array_agg`. Kode divalidasi terhadap registry di service; kode yang tidak lagi
  terdaftar diabaikan saat pengecekan (tidak memberi akses) dan dibersihkan saat role disimpan ulang.
- `grants_all` hanya untuk role template Owner: semua permission terdaftar, termasuk modul yang ditambahkan kelak.
- Profil user (bahasa, zona waktu, foto) adalah atribut identitas global → kolom di `users` (bagian B), bukan per tenant.

### 3. Permission: format & registry
- Format `<modul>.<menu>.<aksi>`, regex `^[a-z][a-z0-9_]{0,31}\.[a-z][a-z0-9_]{0,31}\.(view|create|edit|delete|restore|purge|approve|import|export|print|configure)$`.
  Contoh `org.company.export`, `iam.role.configure`. Tanpa wildcard di database; wildcard `*` hanya di definisi template.
- Registry di kode (`PermissionRegistry`, satu instance global): tiap modul mendeklarasikan di `modules/<m>/permissions.py`
  `register_menu(module, menu, actions=(...), label_key=...)`. Duplikat / format salah → `ValueError` saat impor.
  Bagian A mendaftarkan `org.company|branch|warehouse` (view, create, edit, delete, restore, export, configure) dan
  `iam.member|role` (view, create, edit, delete, configure). `app/modules/registry.py` mengimpor semua `permissions.py`
  sebelum router dipasang sehingga registry lengkap saat startup & test.

### 4. Tenant di access token
- Klaim **opsional** baru `tid` (UUID string) di JWT (ADR 0006 §3). `AccessTokenCodec.issue(..., tenant_id=None)`;
  `decode` memvalidasi `tid` sebagai UUID bila ada; `AccessClaims.tenant_id` & `Principal.tenant_id: UUID | None`.
  Klaim wajib lain tidak berubah; token lama tanpa `tid` tetap sah untuk endpoint tanpa tenant.
- Klaim `tid` hanya penunjuk: keanggotaan aktif **dicek ulang setiap request** (§5), sehingga penonaktifan member
  berlaku seketika tanpa mencabut sesi.
- **Bagian A tidak mengubah login/refresh**: token produksi belum membawa `tid`, jadi semua endpoint ber-permission
  mengembalikan 403 `tenant.not_selected` sampai #3B. Ini aman karena belum ada endpoint bisnis tenant.
  Test memperoleh konteks tenant dengan login normal lalu menerbitkan access token ber-`tid` untuk `sid` yang sama
  lewat codec aplikasi (helper `issue_tenant_token(app, user, session_id, tenant_id)` di `tests/integration`).
- **#3B (ditetapkan di sini agar kontraknya stabil):** `auth_sessions.active_tenant_id` UUID NULL (nama sengaja bukan
  `tenant_id`: tabel global, bukan data milik tenant). `POST /auth/login` dengan `tenant_id` opsional dan
  `POST /auth/switch-tenant {tenant_id}` mengecek keanggotaan aktif di konteks tenant tersebut, menyimpan
  `active_tenant_id`, mencatat `security_events` `tenant.switched`, dan menerbitkan access token ber-`tid`; refresh
  menerbitkan `tid` dari `active_tenant_id`. Penemuan daftar tenant milik user: lihat paragraf di bawah.
- **Implementasi #3B:** migrasi `0008` (`auth_sessions.active_tenant_id` FK `tenants` `ON DELETE SET NULL`;
  `mfa_challenges.requested_tenant_id` membawa tenant lewat tantangan MFA; policy di bawah). Cek keanggotaan
  (login, switch, refresh, verifikasi MFA) berjalan di `tenant_context` + `ensure_tenant_bound` (RLS tetap
  berlaku) dan gagal → 403 `tenant.access_denied` identik (tenant tak ada / bukan member / nonaktif). Refresh
  yang menemukan keanggotaan hilang menerbitkan token tanpa `tid` dan men-NULL-kan `active_tenant_id` (peristiwa
  `tenant.cleared`), bukan error. Karena `iam → auth` (§1), `auth` hanya mendeklarasikan port
  `TenantAccessPort` (`auth/ports.py`); implementasinya di `iam/tenant_access.py` disuntikkan di titik rakit
  `create_app` (`app.state.tenant_access`).
- **Penemuan tenant (#3B):** `GET /auth/tenants` (`authenticated_only`) mengembalikan `{tenant_id, name}` keanggotaan
  aktif milik user sendiri di tenant aktif. `iam_memberships` ber-RLS per tenant, sehingga ditambah policy
  **permissive `FOR SELECT`** `self_membership_select`:
  `USING (user_id = NULLIF(current_setting('app.self_user_id', true), '')::uuid)` — GUC khusus (bukan `app.tenant_id`).
  GUC hanya di-set `set_config('app.self_user_id', <principal.user_id>, true)` (transaction-local) oleh SATU fungsi
  (`list_user_tenants`, `iam/tenant_access.py`) yang menjalankan SQL eksplisit `iam_memberships JOIN tenants` lalu
  mengakhiri transaksi; `scripts/check_orm_banned_apis.py` dan `tests/test_self_user_guc_meta.py` melarang string
  itu di tempat lain; meta-test RLS hanya mengizinkan policy ini (bentuk persis, `SELECT`, tabel itu). Risiko:
  hanya mengungkap keanggotaan user sendiri (policy tanpa hak tulis; tanpa GUC → NULL → 0 baris); celahnya ada bila
  kode lain men-set GUC dengan id user lain, itulah yang dikunci larangan di atas. Penjaga utama: meta-test `pg_policy` (hanya satu policy yang memuat GUC itu). Penolakan tenant saat login tidak mengubah `last_login_at`; aktivasi MFA mengecek ulang keanggotaan (hilang → `tid` dibuang, `tenant.cleared`). Alternatif ditolak:
  fungsi `SECURITY DEFINER` (bergantung owner ber-`BYPASSRLS` yang tidak dijamin di Neon) dan tabel direktori global
  user→tenant (data ganda yang harus disinkronkan dengan keanggotaan).

### 5. `require_permission` (`app/modules/iam/access.py`)
```python
def require_permission(code: str, *, company: Literal["required", "optional", "none"] = "optional") -> Callable[..., Awaitable[AccessContext]]
# pemakaian: access: Annotated[AccessContext, Depends(require_permission("org.company.export"))]
```
- Dependency **`async def` generator (yield)** — wajib async agar contextvar sampai ke endpoint (ADR 0004 §2). Urutan
  (satu transaksi sesi yang sama dengan endpoint):
  1. `get_current_principal` → 401 `auth.unauthenticated`.
  2. `principal.tenant_id is None` → 403 `tenant.not_selected`.
  3. Masuk `tenant_context(tenant_id, user_id=…)`, lalu muat **grant** dalam satu query: `iam_memberships`
     (`user_id`, `status='active'`, tidak terhapus) JOIN `tenants` (`status='active'`) + subquery `bool_or(grants_all)`
     dan `array_agg(DISTINCT p)` atas `unnest(permissions) AS p` (subquery LATERAL) dari role tak terhapus milik member + subquery scope rows.
     Tidak ada / nonaktif / tenant nonaktif → 403 `tenant.access_denied` (pesan identik, tanpa oracle).
  4. `code` tidak ada di set efektif (dan bukan `grants_all`) → 403 `permission.denied`. Cek permission **sebelum**
     company agar user tanpa izin tidak bisa memeriksa keberadaan company.
  5. Header `X-Company-Id`: format salah, tidak ada, terhapus, atau di luar scope → 403 `company.access_denied`
     (identik). `company="required"` tanpa header → 400 `company.required`; `company="none"` mengabaikan header.
  6. Ganti konteks menjadi `TenantContext(tenant_id, user_id, company_id, scope=DataScope(...))`, `yield AccessContext`
     (`user_id`, `tenant_id`, `membership_id`, `company_id`, `permissions: frozenset[str]`, `scope`), reset di akhir.
- Hasil grant di-cache di `request.state` per request (beberapa dependency → satu query). Tanpa cache lintas request
  (serverless; perubahan role berlaku di request berikutnya).
- `code` divalidasi terhadap registry saat `require_permission(...)` dipanggil (deklarasi route) → kode tak terdaftar
  gagal saat impor, bukan saat request.
- Penanda rute lain (fungsi dependency bertanda atribut `__access__`): `public_endpoint` (health, login, refresh,
  reset password), `authenticated_only` (rute auth tanpa tenant: `/me`, `/sessions`, `/logout`, kelak switch-tenant;
  memakai `CurrentPrincipal`), `internal_secret` (router `/api/internal`). Dipasang lewat `dependencies=[...]` router/rute.

### 6. Scope data (CORE-IAM-05)
- `DataScope` (frozen): `all: bool`, `full_companies`, `visible_companies`, `branch_ids`, `warehouse_ids`
  (`frozenset[UUID]`). Dari baris scope: hanya `company_id` → `full_companies`; dengan `branch_id` → `branch_ids`;
  dengan `warehouse_id` → `warehouse_ids`; semua `company_id` → `visible_companies`. `scope_all = true` → `all`.
  **Tanpa baris scope dan `scope_all = false` = tidak melihat data ber-dimensi apa pun** (deny-by-default).
- `TenantContext` mendapat field `scope: DataScope | None = None`. `None` = tanpa pembatasan scope, hanya untuk kode
  sistem/job; request selalu lewat `require_permission`, yang selalu mengisi scope (dijamin meta-test §7).
- Model mendeklarasikan dimensinya: `__scope_columns__ = {"company": "company_id", "branch": "branch_id", "warehouse": "warehouse_id"}`
  (subset). Bagian A: `Company = {"company": "id"}`, `Branch = {"company": "company_id", "branch": "id"}`,
  `Warehouse = {"company": "company_id", "branch": "branch_id", "warehouse": "id"}`.
- Aturan baris terlihat (`framework/scope.py::scope_criteria(model, scope)`), bila `scope.all` = tanpa filter:
  ```
  company ∈ full_companies
  OR (model tanpa dimensi branch/warehouse AND company ∈ visible_companies)   -- master data level company
  OR (company ∈ visible_companies AND (branch ∈ branch_ids OR warehouse ∈ warehouse_ids))
  ```
  (filter cabang/gudang selalu di-AND dengan company terlihat.) Padanan tulis `row_in_scope` lebih ketat: **setiap**
  dimensi non-null harus tercakup, bukan salah satu — company terlihat (atau penuh → semua tercakup); `branch ∈ branch_ids`;
  `warehouse ∈ warehouse_ids`, kecuali untuk model gudang sendiri (`warehouse → id`) yang cakupan cabangnya meliputi
  dirinya. Cabang dari FK gudang di model lain tidak di-resolve (tanpa lookup) → fail-closed. Konsekuensi: user ber-scope
  gudang-saja tidak dapat menulis `Warehouse` yang ber-`branch_id` (cabang tak tercakup) — menolak lebih aman daripada
  memindah gudang ke cabang di luar scope.
  Ditambah `company = ctx.company_id` bila company aktif diset dan model berdimensi company (kecuali `Company` sendiri,
  `__active_company_filter__ = False`, agar daftar pilihan company tetap tampil). `X-Company-Id` valid bila `all` atau
  ∈ `visible_companies`.
- Penerapan: `TenantRepository.select()` menambahkan `scope_criteria` (lapis aplikasi) → `get/list/update/soft_delete`
  ikut; di luar scope = `None`/404 `record.not_found` (sama seperti tenant lain, tanpa oracle). `create`/`update` yang
  nilai kolom dimensinya di luar scope → 403 `scope.denied` (dicek sebelum flush, identik untuk id ada/tidak ada).
  Scope **tidak** di-RLS-kan (lapis 2 tetap per tenant): kebocoran antar-cabang dalam satu tenant hanya dijaga lapis
  aplikasi — risiko diterima (biaya predikat RLS dinamis & kompleksitas GUC larik). Query di luar repository wajib
  memakai `scope_criteria` (review kode).

### 7. Meta-test deklarasi akses
`tests/test_route_access_meta.py`: telusuri `app.routes` (`APIRoute`) dan `route.dependant` secara rekursif; setiap rute
wajib punya **tepat satu** penanda: permission (`require_permission`), `public_endpoint`, `authenticated_only`, atau
`internal_secret`. Rute tanpa penanda / dengan dua penanda → gagal dengan daftar `METHOD path`. Test negatif: app uji
dengan satu rute tanpa penanda membuat fungsi pemeriksa mengembalikan pelanggaran. Juga dicek: setiap kode permission
yang dipakai terdaftar, dan rute `authenticated_only` tidak memakai repository tenant (cukup konvensi + review).
`authenticated_only` sah dengan `CurrentPrincipal` maupun `SetupPrincipal` (pendaftaran MFA, ADR 0007). Rute yang dibuat
sebelum RBAC dan ditutup oleh dependency yang selalu menolak (lampiran #69: `get_tenant_scope`) diizinkan tanpa penanda
lewat `FAIL_CLOSED_PLACEHOLDERS` sampai diganti `require_permission`; test memastikan placeholder itu selalu menolak.

### 8. Template role & provisioning tenant
- `templates.py`: 10 template sebagai daftar pola (`*` per segmen), diekspansi terhadap registry saat seeding:
  `owner` (Owner, `grants_all`), `admin` (Admin, `*.*.*` kecuali `*.*.purge`), `finance` (Finance), `sales` (Sales),
  `purchasing` (Purchasing), `warehouse` (Gudang), `cashier` (Kasir), `hr` (HR), `employee` (Karyawan), `driver`
  (Driver). Template modul yang belum ada mengekspansi ke `org.*.view` saja untuk saat ini; nama tersimpan = nama PRD,
  UI dapat melokalkan berdasarkan `template_key`.
- `iam/provisioning.py::provision_tenant(session, *, name, slug, owner_user_id=None) -> Tenant` = satu-satunya jalur
  pembuatan tenant untuk kode aplikasi (signup #26, seed): `org.services.register_tenant` (fungsi database terbatas, ADR 0022) → `with tenant_context(tenant.id)`
  → insert 10 role + (bila ada) membership owner `scope_all=true` dengan role Owner → `security_events`
  `iam.tenant_provisioned`. Satu transaksi; idempoten per `template_key` (unique parsial). Sinkronisasi template ke
  permission modul baru = bagian B.

### 9. Audit (CORE-IAM-07)
Audit trail tenant (CORE-AUD) belum ada → memakai mekanisme yang ada, **`security_events`** (append-only, ADR 0006 §7),
ditulis di transaksi yang sama dengan perubahannya. Tanpa perubahan skema: `tenant_id` disimpan di `details`
(menambah kolom `tenant_id` pada tabel global akan dianggap tabel tenant oleh meta-test RLS). Event:
`iam.tenant_provisioned`, `iam.role.created|updated|deleted`, `iam.role.permissions_changed`
(`details: {tenant_id, role_id, added[], removed[]}`), `iam.member.roles_changed` (`added_role_ids`, `removed_role_ids`),
`iam.member.scopes_changed` (sebelum/sesudah), `iam.member.status_changed`. `user_id` = aktor; target di `details`.
Guard service (403 `permission.denied`, aktor `None` = kode sistem dikecualikan dari guard aktor): `template_key` &
`grants_all` role tak dapat diubah dan role kustom (`create_role`) tak boleh ber-`template_key`/`grants_all`; Owner aktif
terakhir tak dapat dicopot role-nya atau dinonaktifkan; member tak dapat mengubah role/scope dirinya sendiri; hanya aktor
ber-`grants_all` (Owner) yang boleh memberi/mencabut role Owner. **Larangan eskalasi** (keputusan PO 4 Des 2026):
aktor non-Owner hanya boleh memberi permission yang ia pegang sendiri (gabungan role aktif di membership aktifnya) —
berlaku untuk role yang ditambahkan lewat `assign_roles`, isi `create_role`, dan kode yang **ditambahkan** lewat
`set_role_permissions` (mengurangi tetap boleh). Tanpa aturan di `create_role`/`set_role_permissions`, larangan di
`assign_roles` bisa dilewati dengan menambah izin ke role yang sudah dipegang. Event tambahan: `iam.role.created|updated`.
**Batas scope aktor** (#72 butir 4 & #194, keputusan PO 26 Des 2026): aktor non-Owner tanpa `scope_all` hanya boleh
mengubah akses member yang **seluruh scope saat ini** berada di dalam scope datanya sendiri, baik menambah maupun
mengurangi. Perubahan apa pun lewat `assign_roles` (memberi/melepas role), `set_scopes` (menambah/mengurangi baris,
memberi/mencabut `scope_all`), dan `set_member_status` (menonaktifkan/mengaktifkan ulang) menolak target ber-`scope_all`
atau target dengan baris scope di luar aktor; `set_scopes` juga menolak `scope_all` baru dan baris scope **baru** di luar
aktor. `set_role_permissions` yang menambah atau mencabut kode mensyaratkan setiap pemegang role (aktif maupun nonaktif)
di dalam scope aktor. Untuk member, guard berjalan **sebelum** cek perubahan: permintaan tanpa perubahan (mis. suspend
member yang sudah nonaktif) di luar scope tetap 403, sehingga status/role/scope member lain tidak terbaca lewat 200 vs
403. Aktor non-Owner tanpa membership aktif ditolak. Member tanpa baris scope dan tanpa `scope_all` (tanpa akses data)
tercakup aktor mana pun. Tercakup = aktor `scope_all`, company penuh aktor, atau cabang/gudang yang
sama persis (semantik `DataScope.from_rows`). Membership & baris scope aktor dikunci `FOR SHARE` seperti permission
aktor (filter tenant eksplisit, tidak hanya RLS). `create_membership(..., actor_id=...)` untuk jalur undangan #65: role
Owner hanya oleh Owner, permission ⊆ aktor, `scope_all` hanya oleh aktor ber-scope penuh.
Saat CORE-AUD tersedia, event ini dipindah/diduplikasi ke audit tenant ber-RLS (ADR lanjutan).

### 10. Kode error (Problem Details, pesan id+en di `framework/errors.py`)
| Status | `code` | Kapan |
|---|---|---|
| 401 | `auth.unauthenticated` | token tidak ada/invalid/sesi dicabut (tetap) |
| 403 | `tenant.not_selected` | token tanpa `tid` di endpoint ber-permission |
| 403 | `tenant.access_denied` | bukan member aktif / member terhapus / tenant nonaktif |
| 403 | `permission.denied` | permission tidak dimiliki |
| 403 | `company.access_denied` | `X-Company-Id` salah format/tidak ada/di luar scope |
| 400 | `company.required` | rute `company="required"` tanpa header |
| 403 | `scope.denied` | create/update ke company/branch/warehouse di luar scope |
| 404 | `record.not_found` | baca record di luar scope (tetap) |

## Pembagian implementasi
### Bagian A — PR issue #6 ini (target ≤ ± 700 baris non-test)
1. Migrasi `0006`: 4 tabel §2 + RLS + `UNIQUE (tenant_id, company_id, id)` di `warehouses`; downgrade lengkap.
2. `iam/models.py` + `__scope_columns__` pada model org; `TenantContext.scope`; `core/tenancy/scope.py`; `framework/scope.py`;
   `TenantRepository.select()` + cek `scope.denied` di `create`/`update`.
3. `core/iam/registry.py` + `org/permissions.py` + `iam/permissions.py` + `modules/registry.py`.
4. Klaim `tid` di `tokens.py`, `Principal.tenant_id` (tanpa ubah login/refresh).
5. `iam/access.py`: `require_permission`, `AccessContext`, penanda `public_endpoint`/`authenticated_only`/`internal_secret`,
   dipasang di router auth, health, internal; kode error §10.
6. `iam/templates.py` + `iam/provisioning.py::provision_tenant`.
7. `iam/services.py` minimal (tanpa API): `set_role_permissions`, `assign_roles`, `set_scopes`, `set_member_status`,
   masing-masing menulis `security_events` §9.
8. Test (PostgreSQL nyata, RLS aktif via `app_rls_test`):
   - meta-test rute (positif + negatif); meta-test RLS/FK yang ada meliputi 4 tabel baru otomatis;
   - router uji `GET /export` ber-`require_permission("org.company.export")`: tanpa `tid` → 403 `tenant.not_selected`;
     user dengan role tanpa `export` → 403 `permission.denied`; dengan `export` → 200; member nonaktif / tenant lain →
     403 `tenant.access_denied`; token tanpa header → 401;
   - `X-Company-Id` di luar scope / tak ada / salah format → 403 `company.access_denied` identik; `company.required`;
   - scope: user ber-scope cabang A tidak melihat cabang B & gudang cabang B (`list`/`get` → 404), membuat gudang di
     cabang B → 403 `scope.denied`; `scope_all` melihat semua; tanpa baris scope melihat nol baris;
   - `provision_tenant` membuat tepat 10 role template + membership owner; Owner lolos permission apa pun yang terdaftar;
   - perubahan permission/role/scope/status menghasilkan `security_events` dengan diff yang benar;
   - registry: format salah/duplikat ditolak; `require_permission` kode tak terdaftar → `ValueError`;
   - codec: `tid` opsional, `tid` bukan UUID → `InvalidAccessToken`.
9. Review `security` wajib (jalur sensitif `**/tenancy/**`, `**/security/**`, model otorisasi).

### Bagian B — issue lanjutan
Undangan user via email (status `invited`, token sekali pakai di `email_outbox`), profil (`users.language`, `timezone`,
`photo_key`), endpoint aktivasi/nonaktivasi member, API CRUD role & assignment & scope (dengan permission `iam.*`),
larangan eskalasi di service sudah ada sejak bagian A (§9) — API cukup memanggil service dengan `actor_id`;
sinkronisasi template ke permission modul baru, menu UI berdasarkan permission (`GET /iam/me/permissions`), serta login
dengan tenant / `switch-tenant` (#3B, §4).

## Konsekuensi
- Setiap endpoint baru wajib mendeklarasikan akses; lupa = CI merah. Endpoint bisnis otomatis tenant-bound, scope-bound,
  dan deny-by-default. Biaya: 1 query grant per request (+ 1 query validasi company bila header ada).
- Sampai #3B, token produksi tidak membawa tenant → endpoint tenant belum dapat dipakai klien (diterima: belum ada).
- Scope cabang/gudang hanya di lapis aplikasi; query mentah di luar repository dapat melewatinya.
- Audit IAM sementara di `security_events` (tanpa kolom tenant terindeks); dipindah saat CORE-AUD.

## Alternatif yang ditolak
- **Tenant dari header per request (`X-Tenant-Id`)**: ditolak PO; token terkunci tenant memperkecil salah-konteks di klien.
- **Tabel join `iam_role_permissions`**: banyak baris + soft delete per baris; array lebih ringan untuk ≤ ratusan kode.
- **Permission di klaim JWT**: perubahan role tidak berlaku sampai token kedaluwarsa dan token membengkak.
- **Scope via RLS** (GUC larik cabang/gudang): predikat mahal & rumit di PgBouncer; ditunda sampai ada kebutuhan.
- **Membership sebagai tabel global tanpa RLS**: memudahkan login lintas tenant, tetapi data member tenant terbuka bagi
  bug query; dipertahankan ber-RLS.
- **Kolom `tenant_id` di `security_events`**: bentrok dengan meta-test RLS untuk tabel global.

## Addendum (#72): kunci baca permission aktor
- `_guard_within_actor` menghitung permission aktor lewat query `FOR SHARE` (`with_for_update(read=True)`) atas baris
  `iam_memberships`, `iam_membership_roles`, dan `iam_roles` milik aktor, di transaksi yang sama dengan penulisan.
  Ini mempersempit jendela TOCTOU (pencabutan bersamaan menunggu), bukan menjaminnya mutlak: perubahan di luar
  jalur service, atau setelah transaksi guard commit, tidak tercakup.
- Urutan lock: target dulu (`FOR UPDATE` baris role di `set_role_permissions`, membership di `assign_roles`),
  baru baris aktor `FOR SHARE`. Dua aktor yang mengedit role yang sama tidak lagi deadlock.
- **Serialisasi per tenant (#201):** `create_membership`, `assign_roles`, `set_scopes`, `set_member_status`, dan
  `set_role_permissions` lebih dulu mengambil `pg_advisory_xact_lock(hashtextextended('iam_authz:<tenant>', 0))`,
  sebelum kunci baris mana pun. Guard §9 juga membaca izin role yang diberikan dan pemegang role (beserta scope-nya)
  tanpa kunci baris; tanpa serialisasi, "beri role R ke member di luar scope" dan "tambah izin ke R" yang berjalan
  bersamaan masing-masing lolos guard lalu sama-sama commit. Dengan kunci ini transaksi kedua membaca hasil yang
  pertama (READ COMMITTED) dan ditolak bila perlu. Perubahan IAM satu tenant berjalan satu per satu (jarang, murah);
  tenant lain tidak menunggu. Efek samping: silang antar-aktor (A mengubah B sambil B mengubah A) tidak lagi deadlock.
  Alternatif kunci baris `FOR SHARE` pada role/pemegang ditolak: membentuk urutan kunci baru (membership → role
  vs role → membership) yang rawan deadlock.
  - **Aturan untuk penulis IAM baru** (hapus/pulihkan role, undangan #65, batas kursi): panggil
    `_serialize_authz_changes` sebagai kunci PERTAMA di transaksi. `create_role` dan `update_role` juga
    memanggilnya. Test parametrik `test_every_iam_writer_waits_for_the_tenant_authz_lock` mendaftar semua penulis.
  - Tunggu dibatasi `lock_timeout = 3s` bila pemanggil belum menetapkannya (55P03 → 409, sama dengan ADR 0011).
  - Bergantung pada READ COMMITTED: pada isolasi lebih tinggi snapshot sudah diambil sebelum kunci, jadi helper
    menolak (fail closed).
  - `_lock_target` memuat ulang entitas target (`populate_existing`), sehingga guard tidak memakai salinan lama dari
    identity map transaksi yang sama.
- Deadlock/lock timeout (SQLSTATE 40P01/55P03) dipetakan handler global ke 409 `record.version_conflict`
  (dapat diulang klien), bukan 500.

## Addendum (#260): cek aktor tanpa kode dan batas laju tulis
- `_guard_within_actor` dengan daftar kode kosong tetap mensyaratkan user aktif ber-membership aktif (atau aktor
  sistem). `create_role` selalu mensyaratkan `iam.role.create`, `update_role` `iam.role.edit`, dan
  `set_role_permissions` selalu
  `iam.role.edit` (juga saat menambah kode). Lewat API tidak ada perubahan hak.
- Rute tulis `/iam/*` terautentikasi wajib memakai `dependencies=LIMIT_IAM_WRITES` (60 per menit per pengguna, lintas
  rute; 429 `auth.too_many_attempts` + `Retry-After`), karena penulis yang mengantre kunci tenant memegang koneksi
  database. Permintaan yang ditolak izin pun dihitung. Dijaga meta-test di `test_iam_rate_limit.py`. Rute publik tetap
  memakai batas per IP.
- Jatah per pengguna berlaku lintas tenant (disengaja): berpindah tenant tidak menambah jatah.
- Pengecualian: pencabutan akses (`POST /iam/members/{id}/suspend`, `DELETE /iam/invitations/{id}`) tidak memakai
  jatah ini, agar offboarding darurat tidak tertahan 429. Daftar pengecualian eksplisit di meta-test.

## Addendum (#65): aktif/nonaktif member & pengaman Owner
- API `POST /iam/members/{id}/suspend` dan `/reactivate` (permission `iam.member.edit`, idempoten) memanggil
  `set_member_status`. Member `inactive` ditolak seketika: `_load_grant`/`is_active_member` hanya menerima
  `status='active'` (token yang sudah terbit → 403 `tenant.access_denied`; login ke tenant ditolak; refresh membuang `tid`).
- Guard di service (aktor `None` = sistem, dikecualikan): aktor tidak boleh mengubah status dirinya sendiri (403);
  member ber-role Owner (status apa pun) hanya boleh diubah statusnya/scope-nya oleh Owner (403); tenant tidak boleh
  kehilangan Owner aktif terakhir → 409 `iam.last_owner` (juga berlaku untuk pencopotan role Owner di `assign_roles`).
- Penguncian mengikuti addendum #72: baris membership target `FOR UPDATE` lebih dulu (juga di `set_scopes`), lalu role
  aktor `FOR SHARE`; 40P01/55P03 → 409 `record.version_conflict`. Karena aktor Owner aktif terkunci `FOR SHARE`, ia tidak
  bisa dinonaktifkan bersamaan, sehingga invarian "minimal satu Owner aktif" terjaga untuk jalur API.
- Setiap perubahan menulis `security_events` (`iam.member.status_changed`) selain `audit_log` otomatis.
- Perbaikan review (#128): aktor non-Owner hanya boleh mengubah status member yang izinnya ⊆ izin aktor (aktifkan maupun
  tangguhkan); role aktor selalu dikunci `FOR SHARE` di `set_member_status` dan `assign_roles` (menggantikan cek Owner
  tanpa kunci). Respons 403 (bukan 404) untuk target Owner mengungkap bahwa member itu Owner kepada pemegang
  `iam.member.edit` di tenant yang sama; diterima (data itu sudah terlihat di dalam tenant yang sama, lintas tenant tetap 404).

## Addendum (#65): API role
- `GET /iam/permissions` (katalog per menu) dan `GET /iam/roles[/{id}]` butuh `iam.role.view`; `POST /iam/roles` butuh
  `iam.role.create`; `PATCH /iam/roles/{id}` (`If-Match` wajib) butuh `iam.role.edit` dan mengubah nama, deskripsi,
  dan/atau seluruh daftar permission dalam satu transaksi lewat `services.edit_role`.
- `edit_role` memakai guard §9 yang ada dan lebih ketat dari `set_role_permissions`: aktor non-Owner harus memegang
  **semua** permission role itu saat ini, dan semua pemegangnya harus di dalam scope aktor. Berlaku juga untuk
  nama/deskripsi, karena role yang namanya ditukar dapat menipu orang yang menugaskannya. Guard berjalan sebelum cek
  versi, jadi 409 tidak membocorkan perubahan pada role di luar jangkauan aktor.
- Aktor non-Owner juga tidak boleh **mengubah permission role yang ia pegang sendiri**: tanpa batas ini, izin yang
  dipinjamkan lewat role sementara bisa disalin ke role sendiri dan bertahan setelah role sementara dicabut. Aktor
  ber-scope terbatas tidak boleh menyentuh role template, karena template dipakai seluruh tenant (role tanpa pemegang
  lolos cek pemegang). Keduanya hanya di `edit_role`; `set_role_permissions` (kode sistem) tidak berubah.
  Daftar permission juga tidak dapat diubah bila salah satu pemegang role itu (aktif maupun nonaktif) berizin lebih luas
  dari aktor, atau Owner (#258, keputusan PO 27 Des 2026): tanpa ini, aturan #128 bisa dilewati lewat role kecil yang juga
  dipegang member itu. Nama/deskripsi tetap boleh. Konsekuensi yang diterima: role dasar yang dipakai bersama hanya bisa
  diubah izinnya oleh admin yang setara dengan pemegang terkuatnya, atau Owner.
  Yang **tidak** dicegah (akibat aturan "boleh memberi izin yang dipegang"; tercatat di audit): dua admin saling
  menyalin izin ke role masing-masing, dan aktor ber-scope terbatas menambah izinnya ke role kustom tanpa pemegang yang
  kelak ditugaskan orang lain. API member wajib menampilkan isi role saat menugaskan.
- `iam.role.create`/`iam.role.edit` dicek ulang setelah kunci tenant didapat (`add_role`, `edit_role`).
- Nama role dinormalkan NFKC dan karakter tak terlihat ditolak, sehingga nama tiruan bentrok dengan aslinya. Huruf serupa
  dari aksara lain (mis. "О" Kiril) tidak dideteksi: UI wajib menampilkan penanda role bawaan dari `template_key`.
- Kode permission usang tidak dikirim di respons dan tidak dihitung guard role. Guard member (`_role_permissions`)
  masih menghitungnya: menugaskan role berisi kode usang ditolak untuk non-Owner, karena kode itu memberi hak lagi bila
  menunya kelak didaftarkan ulang (#260).
- User yang dinonaktifkan platform (`users.is_active`) dianggap tanpa izin oleh guard, walau request-nya sudah lolos
  autentikasi sebelum menunggu kunci tenant (#260).
- Role Owner: label hanya oleh Owner, daftar permission tidak pernah dapat diubah (403). `template_key`/`grants_all` tidak
  diterima di body (422). Kode permission tak terdaftar → 422; nama kembar (tanpa beda huruf besar/kecil) → 409
  `iam.role_name_conflict`.
- Pemegang `iam.role.view` melihat isi semua role tenant (konfigurasi tenant, bukan data ber-scope).

## Addendum (#271): hapus role
Keputusan PO 28 Des 2026: role yang masih dipakai tidak dapat dihapus. Alternatif "lepas otomatis dari semua tempat"
ditolak, karena akses anggota dan jalur persetujuan berubah tanpa disadari.
- `DELETE /iam/roles/{id}` (`If-Match` wajib) butuh `iam.role.delete`; soft delete, event `iam.role.deleted`. Role tidak masuk
  Recycle Bin. Role Owner selalu 403. Batas aktor non-Owner sama dengan mengubah role (`_guard_role_reach`), dan berjalan
  sebelum cek versi dan pemakaian: role di luar jangkauan selalu 403, tidak pernah 409.
- 409 `iam.role_in_use` dengan `errors[].code` = tempat pemakaian: `member` (anggota aktif maupun nonaktif), `approval`
  (versi alur draf/terbit, juga pada alur nonaktif, atau permintaan yang masih menunggu menurut snapshot-nya),
  `custom_field` (definisi aktif yang membatasi role). Pemeriksaan melihat seluruh tenant, bukan scope aktor.
- **Hook, bukan impor:** `iam` tidak mengenal modul pemakai. Modul yang menyimpan `role_id` mendaftarkan pemeriksa lewat
  `iam.role_usage.register_role_usage` di `app/main.py` dan menambah pesan `iam.role_in_use.item.<jenis>`.
  `tests/test_role_usage_meta.py` gagal bila ada kolom baru yang merujuk role tanpa pemeriksa; rujukan di dalam JSONB
  (mis. `route_snapshot`) tidak terdeteksi otomatis.
- **Lomba dengan rujukan baru:** `delete_role` mengunci baris role `FOR UPDATE` lalu memeriksa. Perubahan role dan member
  memakai `FOR NO KEY UPDATE`, sehingga tidak menunggu transaksi yang hanya merujuk baris itu. Penugasan ke anggota sudah
  berurutan lewat kunci tenant (#201). Modul lain wajib memakai `services.lock_active_roles` (`FOR KEY SHARE`) sebelum
  menyimpan rujukan; approval memakainya saat menambah level, menerbitkan versi, dan mengajukan dokumen. Endpoint
  definisi field kustom belum ada; saat dibuat, ia wajib memakai fungsi yang sama untuk membuat, mengubah, dan
  mengaktifkan ulang definisi (definisi nonaktif boleh merujuk role yang sudah dihapus).
- FK menerima role yang sudah dihapus, jadi `assign_roles` dan `create_membership` menolaknya sendiri (422
  `record.reference_invalid`). Guard `_role_permissions` kini mengabaikan role terhapus, sama dengan hak yang sebenarnya
  berlaku dan dengan `_guard_role_holders_not_stronger` (#260).
- Keterbatasan: level alur approval belum bisa diubah atau dihapus, dan draf baru menyalin versi terbit. Role yang pernah
  dipakai suatu alur karena itu belum bisa dilepas dari alur tersebut (#277).

## Addendum (#65): API member
- `GET /iam/members` (cari nama/email, filter status) dan `GET /iam/members/{id}` butuh `iam.member.view`;
  `PUT /iam/members/{id}/roles` dan `PUT /iam/members/{id}/scopes` (`If-Match` wajib, mengganti seluruh daftar) butuh
  `iam.member.edit` **dan** `iam.member.view`, karena responsnya memuat detail member. Maksimal 50 role dan 100 baris scope:
  baris ditulis satu per satu di bawah kunci tenant.
- **Jangkauan baca = jangkauan ubah.** Aktor non-Owner tanpa `scope_all` hanya melihat member yang seluruh scope-nya di
  dalam scope-nya sendiri (termasuk member tanpa scope), ditambah dirinya sendiri. Di luar itu 404, sama dengan tidak ada,
  untuk detail maupun `PUT`. `suspend`/`reactivate` tetap 403 (addendum #128, risiko diterima). Syarat SQL di
  `members.visible_to` adalah cermin `services._check_within`; `test_reach_is_the_same_for_list_detail_and_edit` menjaga
  keduanya tetap sama.
- `PUT` memakai guard §9 (`assign_roles`, `set_scopes`) ditambah: diri sendiri selalu 403; aktor non-Owner tidak dapat
  mengubah **role** member yang izinnya lebih luas dari miliknya, sama dengan aturan status dan scope (#128);
  `iam.member.edit` dicek ulang setelah kunci tenant didapat (sejak #260 juga di `suspend`/`reactivate`).
- `version` membership kini naik juga saat role atau scope-nya berubah. Tanpa ini, form lama milik admin A dapat
  mengembalikan akses yang baru dicabut admin B (409 `record.version_conflict`).
- Role dan unit yang **ditambahkan** harus masih ada (422 `record.reference_invalid`; FK saja menerima yang di Recycle Bin).
  Baris lama yang unitnya sudah dihapus boleh tetap ada. Untuk aktor ber-scope terbatas, unit di luar scope dan unit yang
  tidak ada sama-sama 403.
- Detail member memuat isi role (kode permission), sehingga pemegang `iam.member.view` melihatnya tanpa `iam.role.view`.

## Addendum (#65): undangan anggota
Keputusan PO 29 Des 2026: undangan dikirim lewat **email dan/atau tautan yang disalin** admin.
- **Data (migrasi `0023`).** Undangan = membership `invited` + baris `iam_invitations`. `iam_memberships.user_id` boleh
  NULL hanya untuk status `invited` (CHECK); baris `users` baru dibuat saat undangan diterima, jadi mengundang alamat
  orang lain tidak membuat akun atas namanya. Role dan scope sudah terpasang di membership itu, sehingga guard §9, kuota
  `max_users`, dan "role masih dipakai" berlaku tanpa pengecualian. Undangan memegang kursi sampai diterima atau dicabut,
  juga setelah kedaluwarsa. Endpoint member menganggapnya tidak ada (404): status `invited` tidak bisa diaktifkan admin.
- **Token.** Dua token terpisah per undangan (email, tautan), 256 bit, berlaku 3 hari, hanya SHA-256 yang disimpan. Token
  baru mematikan token lama di jalur yang sama; menerima atau mencabut mematikan keduanya. Token diawali id tenant
  (bukan rahasia) supaya pencarian tetap di dalam RLS tenant itu, tanpa jalur bypass. Tautan memakai fragment `#token=`.
  Email yang belum terkirim menyimpan token di `email_outbox.params` sampai terkirim, sama dengan reset password.
- **Token terikat pada pembuatnya** (`*_issued_by`). Saat dipakai, guard yang sama dijalankan lagi terhadap pembuat token:
  bila ia disuspend, kehilangan izin mengundang, atau role undangan diperluas melebihi izinnya, token dianggap tidak
  berlaku. Tanpa ini orang yang disuspend bisa kembali lewat tautan yang ia salin sebelumnya. Admin lain tinggal mengirim
  ulang atau membuat tautan baru.
- **Mengundang/mengelola** butuh `iam.member.create` (dan `iam.member.view`, dicek ulang di bawah kunci tenant). Scope dan
  permission yang diundang harus di dalam milik aktor. Kirim ulang, buat tautan, dan cabut mengikuti jangkauan daftar
  member (di luar = 404); undangan yang izinnya lebih luas dari aktor = 403, karena pemegang tautan mendapat izin itu.
- **Menerima.** Email yang belum punya akun: `register` (nama + kata sandi) membuat akun lalu mengaktifkan membership,
  tanpa memberi sesi. Email yang sudah punya akun: harus masuk sebagai akun itu, lalu `accept`; `register` ditolak 409,
  jadi tautan tidak pernah bisa mengganti kata sandi akun yang ada. Paket baca-saja atau tenant nonaktif menolak.
  Mencabut undangan tetap boleh saat paket baca-saja (hanya mengurangi akses, seperti #259).
- **Batas laju:** 60/jam per admin, 60 percobaan token/15 menit per IP, 200 email/24 jam per tenant, dan 5 email/24 jam per
  kotak surat penerima (lintas tenant; label `+` diabaikan). Tenant Trial: 20 undangan/24 jam, termasuk yang tautannya
  disalin (#384). Batas dihitung setelah guard lolos. Karena lintas tenant, 429 bisa berarti tenant lain juga sedang
  mengundang alamat itu (diterima).
- **Data pribadi:** email undangan disamarkan di `audit_log` dan `security_events`. Baris undangan yang dicabut atau
  kedaluwarsa belum punya masa simpan; ikut kebijakan retensi umum nanti.
- **Risiko yang diterima PO:** tautan yang disalin tidak membuktikan kepemilikan email; siapa pun yang memegangnya bisa
  bergabung memakai alamat yang diundang selama akunnya belum ada. Audit mencatat jalurnya (`via`: `email`/`link`).
- **Email terbukti (#289):** akun dari tautan salinan bertanda belum terbukti (ADR 0006 §6). Pemilik asli alamat itu bisa
  mengambil alih lewat reset password atau pendaftaran mandiri (#384), yang juga melepas MFA. `provision_tenant` menolak Owner yang emailnya belum
  terbukti (`OwnerEmailUnverified`); signup mandiri (#26) wajib lewat jalur itu. Undangan ber-role Owner ke tenant yang
  sudah ada tidak dibatasi: hanya Owner tenant itu yang bisa membuatnya.
- **Sisa risiko (#289):** bila pemilik asli alamat bergabung ke tenant lain dengan akun buatan orang lain, pembuat akun itu
  tetap bisa masuk (juga ke tenant tersebut) selama ia tahu password-nya, sampai pemiliknya mereset password.
- **Nama yang diisi pelanggan (#26):** di email dan halaman undangan, nama tenant dan pengundang selalu lewat
  `core.plain_name.plain_name`: satu baris, maks. 80 karakter, dan titik, `:`, `//`, atau `\` dipisah supaya aplikasi email tidak
  menjadikannya tautan web. Keduanya di baris sendiri, bukan di dalam kalimat. Pengundang = pembuat tautan, atau pengirim email.
  Sisa yang diterima: nomor telepon di dalam nama masih bisa diketuk di ponsel, dan nama tetap bisa meniru orang atau
  perusahaan lain; karena itu penerima diminta mengabaikan undangan dari orang yang tidak dikenal.
- **Email notifikasi (#372, keputusan PO 30 Des):** hanya ke alamat yang sudah terbukti, dan isian pelanggan di dalamnya lewat
  `plain_name` (ADR 0017 §6).
- Pengundang mengetahui apakah suatu email sudah menjadi member tenantnya. Hanya token dari email yang menyebut apakah
  emailnya punya akun; tautan salinan tidak (#384, ADR 0022, beserta sisa risikonya).

## 12. Addendum: foto profil (29 Des 2026, #65)

- **Milik akun, bukan tenant.** Sama seperti nama, foto melekat pada `users` dan terlihat di semua tenant tempat orang itu
  menjadi anggota aktif. Yang boleh melihatnya: pemiliknya, dan pemanggil yang boleh melihat member itu (`iam.member.view` +
  cakupan §9). Member nonaktif tidak lagi memperlihatkan fotonya di tenant itu.
- **Disimpan di database (`user_photos`), bukan `ObjectStorage`.** Kunci objek wajib berawalan tenant (ADR 0009), sedangkan akun
  tidak bertenant; kalau disimpan di prefiks satu tenant, fotonya ikut hilang saat tenant itu dibersihkan. Ukurannya dibatasi
  100 KB per akun (CHECK di tabel). Tinjau ulang bila adapter S3 sudah ada dan ukuran database menjadi masalah.
- **Hanya JPEG, maksimal 512 px per sisi.** Web memotong foto menjadi persegi 256 px sebelum mengirim. Server menelusuri struktur
  berkas tanpa men-decode gambar (tanpa dependensi baru), membuang semua metadata (EXIF bisa memuat lokasi GPS) dan data di
  belakang gambar, serta menolak berkas terpotong atau ber-scan berlebihan. Tanpa decode, byte sembarang masih bisa terselip di
  dalam tabel atau data scan; isinya selalu dikirim sebagai `image/jpeg` dengan `nosniff`, jadi tidak bisa dijalankan.
- **Hapus = benar-benar dihapus.** Log keamanan mencatat `profile_updated` dengan nama field saja. Batas: 20 unggahan per jam per akun,
  termasuk yang ditolak.
- **Tanpa mengubah CSP.** Web mengambil foto lewat API ber-token lalu menggambarnya di `<canvas>`. (`img-src` baru
  mengizinkan `blob:` sejak pratinjau lampiran, ADR 0009 addendum #319.)

## 13. Addendum: pemilih perusahaan untuk semua anggota (30 Des 2026, #351, keputusan PO)

- **Masalah:** halaman modul meminta perusahaan aktif, tetapi pemilihnya membaca `GET /org/companies` yang butuh
  `org.company.view`. Anggota yang hanya punya izin modul tidak bisa memilih perusahaan, jadi modulnya tidak terpakai.
- **Keputusan:** setiap anggota boleh membaca **kode dan nama** perusahaan di dalam cakupan datanya sendiri, tanpa izin
  tambahan, lewat `GET /org/companies/choices` (`require_member`). Cakupan cabang atau gudang ikut memperlihatkan
  perusahaannya. Data lain (NPWP, alamat, pengaturan) tetap butuh `org.company.view`.
- Endpoint ini tidak menerima pencarian, urutan, atau filter, karena hasil saringan bisa membocorkan field yang tidak
  dikirim. Menambah field ke `CompanyChoice` butuh keputusan PO.
- **Alternatif yang ditolak:** editor role menambahkan `org.company.view` untuk modul per perusahaan. Anggota jadi melihat
  seluruh data perusahaan hanya supaya bisa memilihnya.
