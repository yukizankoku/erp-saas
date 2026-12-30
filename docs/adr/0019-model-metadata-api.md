# 0019 — Metadata model untuk halaman list & form generik

**Status:** Diusulkan (20 Des 2026) · **Kebutuhan:** CORE-UX-01..03 (PRD §7.21), §7.0 · **Issue:** #21 ·
**Rujukan:** ADR 0004, 0008, 0010, 0012, 0013, 0018; kompatibel (tidak bergantung) dengan ADR 0014 (PR #82),
ADR 0015 (PR #94), API audit (PR #98)

## Konteks
`web/src/records/` (ListView, FormView, Lookup, savedViews) sudah berjalan di atas metadata statis `meta.ts` dan
sumber data in-memory (`datasource.ts`). PRD §7.0 menuntut setiap model `BaseRecord` yang terdaftar **otomatis**
mendapat halaman list & form standar. Yang belum ada: (1) cara model backend mendeklarasikan metadata UI tanpa
menduplikasi SQLAlchemy/Pydantic/manifest, (2) endpoint metadata yang difilter per user, (3) kontrak data list di
server (paging, filter, sort, cari, group by) yang tahan 10 ribu+ baris, (4) wiring panel samping. Risiko utama:
kebocoran field lewat metadata/filter/sort, endpoint generik yang melewati logika service, dan rute baru tanpa uji
isolasi tenant.

## Keputusan

### 1. Identitas model & sumber kebenaran
- **Kunci model** = `<modul>.<entitas>` (mis. `org.company`) — sama dengan `parent_model` lampiran (ADR 0009) dan
  `model_key` dynamic fields (ADR 0014). Modul pemilik diturunkan dengan `module_of(model)` (ADR 0013), bukan
  diulang di manifest.
- Metadata **diturunkan**, bukan ditulis ulang, dari tiga sumber, dengan prioritas:
  | Aspek | Sumber |
  |---|---|
  | Daftar field yang terekspos | **Skema Pydantic `Read`** (field di luar `Read` tidak pernah muncul di metadata/list) |
  | Tipe & panjang | kolom SQLAlchemy (`String`→`text`, `Numeric`→`number`, `Date/DateTime`→`date/datetime`, `Boolean`→`boolean`, FK `tenant_fk`→`reference`, CHECK `IN (...)`/`Enum`→`select`) |
  | `required`, batas input | skema Pydantic `Create`/`Update` (`Field(..., max_length=...)`) |
  | Modul, permission `view/create/edit/delete`, aktif/tidak | manifest + registry permission (konvensi `<modul>.<menu>.<aksi>`, ADR 0008/0013) |
  | Workflow approval | `__approval__ = ApprovalSpec` (ADR 0018) → status `approval_status` + aksi submit/approve/reject otomatis |
  | Yang tak bisa diturunkan | deklarasi `__ui__` (di bawah) |
- **Deklarasi `__ui__`** (`app/framework/ui_meta.py`, dataclass beku, tanpa teks — hanya kunci i18n):
  ```python
  class Company(BaseRecord, Base):
      __ui__ = ModelUI(
          key="org.company", read_schema=CompanyRead, create_schema=CompanyCreate, update_schema=CompanyUpdate,
          title_field="name", list_columns=("code", "name", "city", "is_active"),
          searchable=("code", "name"), sortable=("code", "name", "created_at"), filterable=("is_active", "city"),
          fields={"parent_id": FieldUI(ref="org.company"), "notes": FieldUI(widget="textarea", tab="records.tab.notes")},
          workflow=WorkflowUI(field="status", states=(...), actions=(ActionUI("post", perm="...", from_=("draft",),
                              to="posted", risky=True, endpoint="post"),)),
          endpoints=Endpoints(base="/org/companies"),
      )
  ```
  Label: konvensi kunci `field.<modul>.<entitas>.<field>` dan `model.<modul>.<entitas>[.plural]`; opsi select
  `enum.<modul>.<entitas>.<field>.<value>`. Katalog i18n tetap di frontend (id/en); meta-test memastikan setiap
  kunci yang dihasilkan ada di katalog `id` dan `en`.
- **Deny-by-default untuk kapabilitas query:** `searchable/sortable/filterable/groupable` **opt-in eksplisit** per
  field. Field `select`/`boolean`/`reference` yang `filterable` otomatis `groupable`. Kolom sistem (`tenant_id`,
  `deleted_*`, `delete_batch_id`, `custom_fields` mentah) tidak pernah terekspos; `created_at/updated_at/created_by`
  hanya bila ada di skema `Read`.
- **Meta-test** (`tests/test_ui_meta.py`): setiap model ber-`__ui__` — key unik & cocok dengan `module_of`; semua field
  yang disebut ada di skema `Read`; `sortable/filterable` punya indeks yang diawali `tenant_id` (atau tabel ditandai
  `small=True`); kolom di `__audit_redact__`/terenkripsi tidak boleh `searchable/sortable/groupable`; `ref` menunjuk
  key terdaftar; permission aksi terdaftar; `endpoints.base` adalah rute yang benar-benar ada dengan penanda
  `permission` yang cocok (`view` untuk GET list).

### 2. Endpoint metadata
`GET /api/v1/meta/models/{model_key}` (modul core baru `meta`, controller tipis, service murni dari registry):
- **Akses:** penanda `member` lewat `require_member` (`_load_grant`, sama dengan `GET /modules/menu`) — konteks
  tenant, `X-Company-Id`, dan `DataScope` diisi seperti biasa; `require_permission`/`require_member` **tidak diubah**.
  Service lalu memeriksa kode permission `view` entitas (dari registry `__ui__`, kode yang sudah terdaftar) di
  `AccessContext.permissions` dan status modul (`ModuleService`, `strict_unscoped` seperti ADR 0012) — pola yang
  sama dengan otorisasi per entitas Recycle Bin. Key tak dikenal, modul nonaktif, atau tanpa permission `view` →
  **404 `meta.model_unknown` yang identik** (tanpa oracle keberadaan model/modul).
  Tanpa token → 401 seperti biasa.
- **Respons** (`ModelMetaRead`, bentuk = `ModelMeta` di `meta.ts` + tambahan): `meta_version`, `key`, `labelKey`,
  `pluralLabelKey`, `idKey`, `titleField`, `fields[]` (`key, labelKey, type, required, readOnly, maxLength,
  options, ref{model,labelField}, listDefault, searchable, sortable, filterable{ops}, groupable, tab, widget,
  custom`), `workflow`, `actions` (CRUD: `create/edit/delete/export/import/print` → boolean milik user),
  `panels[]`, `endpoints`.
- **Workflow persetujuan** diturunkan dari `__approval__`: status = opsi `approval_status`, `locked: true` pada status yang
  mengunci isi record, dan satu aksi `submit` dengan `endpoint` (sufiks di bawah `endpoints.base/{id}`). Keputusan approver
  ada di kotak masuk, bukan di record. Panel `approval` muncul bila pengguna punya `core.approval.view`.
- **Filter per user:** aksi workflow yang permission-nya tidak dimiliki **dihapus** (bukan `disabled`); aksi CRUD
  dihitung dari `AccessContext.permissions`; field bertanda `read_perm` (lihat §6) dihapus bila user tak berhak;
  `writePerm` tak dimiliki → `readOnly: true`. Panel hanya muncul bila model mendukung **dan** user punya permission
  panel (§4).
- **Dynamic fields (ADR 0014, opsional):** bila `CustomizableRegistry` memuat key itu, definisi efektif untuk
  `X-Company-Id` aktif (tenant ∪ company, override company) yang **terlihat** oleh role user digabung sebagai
  `fields[]` dengan `key = "cf.<field_key>"`, `custom: true`, label dari JSONB definisi (sudah teks, bukan kunci
  i18n → `label: {id, en}`), `filterable` sesuai definisi; `editable_role_ids` → `readOnly`. Tanpa company aktif:
  definisi tenant saja (aturan ADR 0014 §6). Bila PR #82 belum merged, langkah ini *no-op* lewat port
  `CustomFieldSource` (default kosong) — ADR ini tidak bergantung padanya.
  **Tersambung (#192):** adapter `app/modules/meta/custom_fields.py` membaca `CustomFieldService.effective_fields`
  dan menyaring dengan `is_visible`/`is_editable` (role & `grants_all` dari `AccessContext`; `require_member` kini
  mengisinya). Pemetaan tipe:
  - `text` → `text`; `integer`/`decimal` → `number`; `money`, `date`, `datetime`, `boolean` tetap.
  - `choice` → `select` dengan label opsi dari definisi; `multi_choice` → `select` + `multiple: true` (kunci aditif).
  - `relation` → `reference` dengan `ref.model = target_model`.
  - `file` dilewati: tidak ada tipe metadata, lampiran lewat panel.
  - `filterOps` mengikuti operator field kustom: `eq`/`in`, atau `contains` untuk `multi_choice`.
  - Kunci aditif untuk form (#231): `maxLength` (teks; > 255 → `widget: textarea`), `scale` (`0` = bilangan bulat,
    nilainya dikirim sebagai angka JSON), `currency` (uang dengan mata uang tetap), `defaultValue`.
    `autoNumber` = kosong saat membuat berarti nomor dari seri penomoran (ADR 0021 §7).
  - Field bawaan memakai kunci aditif yang sama untuk form: `defaultValue` (default skema `Create`) dan `nullable`
    (kolom boleh kosong; form mengirim `null`, bukan teks kosong). `exportable: false` = kolom redaksi: tampil di
    layar, ditolak di berkas ekspor (ADR 0015 B1); web tidak mengirim kolom itu.
  - `personal: true` (#350) = data pribadi: kolom `__audit_personal__`, atau field kustom yang key-nya ditandai di
    perusahaan mana pun atau bernama sensitif. Aturannya sama dengan penyamaran di log audit; ekspor tetap boleh.
  - Web tidak menawarkan filter untuk `datetime` dan uang tanpa mata uang tetap: operatornya hanya cocok-persis.
  - Urutan: `tab`, `section`, `sort_order`, key.
  - Label dan opsi adalah teks bebas dari admin tenant: frontend wajib merendernya sebagai teks saja (bukan HTML,
    Markdown, atau `href`).
  - Tanpa `X-Company-Id`, field level tenant tetap tampil walau override company menyembunyikannya (ADR 0014 §6).
    Endpoint record yang kelak memakai `CustomFieldService.serialize` wajib menjaga nilai field seperti itu.
- **Cache/ETag:** metadata dihitung di server per request (murah: registry in-memory + 1 query definisi custom
  field). `ETag` lemah = hash(`meta_version`, hash registry saat startup/build, hash himpunan permission terurut,
  `company_id`, penanda definisi custom field). Penanda = digest isi field kustom yang dikirim ke pemanggil
  (#192), sehingga ETag juga berubah saat visibilitas/label/opsi berubah. `Cache-Control: private, no-cache`,
  `Vary: Authorization, X-Company-Id`; `If-None-Match` cocok → 304. Tidak ada cache bersama/CDN dan tidak ada cache
  server lintas user. Frontend menyimpan di memori per sesi (bukan `localStorage`) dan membuang saat ganti
  tenant/company/logout.
- **Versi:** path tetap `/api/v1`; `meta_version` (integer, mulai 1) naik hanya untuk perubahan tak kompatibel.
  Perubahan aditif (field/tipe/panel baru) tanpa naik versi; frontend **wajib** mengabaikan kunci tak dikenal dan
  merender tipe field tak dikenal sebagai teks read-only.
- `GET /api/v1/meta/models` (indeks ringkas `key, labelKey, route`) **ditunda** — menu dinamis (ADR 0012) sudah
  menjadi daftar halaman.

### 3. Data list: endpoint per modul dengan grammar standar framework (bukan `/data/{model}` generik)
**Pilihan:** setiap modul tetap memiliki endpoint list/get/create/update/aksinya sendiri; framework menyediakan
**satu** implementasi grammar query yang dipakai semua endpoint list. Metadata memberi tahu frontend di mana
endpointnya (`endpoints.base`, `endpoints.actions[key]`).

Alasan: (a) `require_permission` dengan kode tetap, `require_module`, dan `IsolationSpec` per rute tetap berlaku
apa adanya — endpoint `/data/{model}` generik butuh otorisasi dinamis untuk tulis dan satu permukaan serangan lebar;
(b) create/update/aksi wajib lewat service modul (hook, validasi bisnis, approval lock, penomoran) — CRUD generik
akan melewatinya; (c) grammar tetap seragam karena diimplementasi sekali.

**Grammar** (`app/framework/list_query.py`: dependency `ListParams` + `apply_list_query(select, model_ui,
params, access)` di atas `TenantRepository.select()` — scope & soft delete tetap dari repository):
- `page` (≥1), `page_size` (1..200, default 50); `q` (2..100 karakter, `ILIKE` ter-escape `%`/`_` atas
  `searchable`, OR antar kolom; indeks `pg_trgm` disarankan untuk tabel besar).
- `sort=-created_at,code` (maks. 3 kunci, hanya `sortable`); selalu ditambah `id` sebagai tie-breaker agar paging
  deterministik.
- `filter[<field>][<op>]=<value>`; op per tipe: `eq, ne, in` (≤ 50 nilai), `gt, gte, lt, lte, between` (angka,
  tanggal), `contains` (text, ILIKE), `isnull` (`true/false`). Nilai di-parse sesuai tipe kolom (gagal → 422).
  `filter[cf.<key>][eq|in|contains]` didelegasikan ke ADR 0014: endpoint org (company/branch/warehouse) memisahkannya
  dengan `split_custom_filters`; endpoint lain tetap 422. Nilai berupa teks: `in` dipisah koma, boolean `true|false`,
  `money` = nominal saja (hanya definisi bermata uang tetap). Definisi mengikuti `company_id` kueri, lalu `X-Company-Id`.
  Skema `Read` org membawa `custom_fields` (hanya key yang terlihat pemanggil; relasi tak terlihat → `null`) dan gudang
  membawa `branch_id_label`. Menulis `custom_fields` lewat HTTP belum tersedia (#231).
- `group_by=<field>` (hanya `groupable`): respons menambah `groups: [{key, label, count}]` dari `GROUP BY` atas
  kueri terfilter yang **sama** (maks. 200 grup, `groups_truncated: true` bila lebih); baris diurutkan per grup lalu
  `sort`. Cocok dengan `GroupInfo` di `datasource.ts`.
- `fields=` (proyeksi kolom) **ditunda**; respons memakai skema `Read` modul.
- Respons: `{items, page, page_size, total, total_exact, has_more, groups?}` — perluasan aditif `_PageOut` yang ada.
  `total` = `count(*)` dari subkueri ber-`LIMIT 100001`; lebih dari itu `total_exact: false`.
- **Satu error untuk semua penolakan field:** field tak dikenal, tak terekspos, tak berhak dibaca, atau tidak
  ber-flag kapabilitas → 422 `list.field_not_allowed` dengan `loc` param saja (tanpa membedakan alasan).

**10 ribu baris:** server selalu mem-paging; frontend memakai tabel virtualized dengan *window* halaman
(`page_size` 100, prefetch halaman tetangga, maks. ±10 halaman di memori, halaman lain dibuang), scroll ke posisi
mana pun = fetch halaman yang sesuai dari `total`. Offset paging dengan indeks `(tenant_id, <sort>, id)` cukup untuk
skala ini; *keyset pagination* ditunda sampai ada model > 100 ribu baris/tenant. Pilih/aksi massal atas "semua hasil
filter" dikirim sebagai **filter**, bukan daftar id, dan dieksekusi server dengan pemeriksaan permission per baris
(ditunda ke issue aksi massal; v1: aksi massal atas baris terpilih ≤ 200).

**Hapus massal (v1):** web mengirim satu `DELETE` ber-`If-Match` per baris (paling banyak 4 sekaligus), bukan endpoint
massal. Izin, cakupan, versi, rujukan, dan kunci dokumen jadi diperiksa di jalur yang sama dengan hapus satuan, dan tiap
baris tercatat sendiri di audit dan Recycle Bin. Akibatnya hasilnya bisa sebagian: baris yang ditolak disebut beserta
alasannya, dan yang belum diproses (dihentikan, izin dicabut, jaringan putus) tetap terpilih.

**Lookup (field `reference`):** memakai endpoint list model target (`q`, `page_size=20`) dengan permission `view`
target. Tanpa permission itu, field tampil read-only dengan label dari baris induk. Skema `Read` model induk
menyertakan `<field>_label` (hanya label/`title_field` target, tidak ada kolom lain) — label referensi dianggap
bagian dari record yang sudah boleh dibaca user.

**Saved view:** disimpan di server (addendum #367); web memakai `SavedViewStore` ber-API, `localStorage` hanya untuk halaman
contoh tanpa API. Saved view yang menyebut field yang kini tak terlihat diabaikan diam-diam saat dimuat.
Pilihan kolom disimpan per pengguna, tenant, dan model; perusahaan aktif per pengguna dan tenant (#365); favorit menu
dan tenant terakhir per pengguna (`auth/userStorage.ts`, #353, #373). Kunci
lama tanpa pemilik dihapus saat masuk. Preferensi baru di `localStorage` yang memuat isian atau kebiasaan pengguna wajib memakainya.

**Addendum (#367):** saved view pribadi kini tersimpan di server (`saved_views`, `/api/v1/views`; maks. 50 per pengguna dan
model, hapus permanen) dan mensyaratkan izin `view` model-nya (404 seperti metadata). Model ini sengaja tidak diaudit
(`__audit_disabled__`): definisi dan nama bisa memuat nilai filter field `personal`. Isolasi antar-pengguna di repository;
RLS hanya antar-tenant. Tampilan bersama tetap di luar lingkup (butuh keputusan PO). Tampilan lama di `localStorage` diunggah sekali saat daftarnya dibuka, lalu kunci
lokalnya dihapus (yang ditolak karena nama/batas/isi/model tak boleh diakses dibuang). `definition` = JSONB biasa tanpa enkripsi
field dan tidak ikut terhapus saat anggota dikeluarkan; sebelum HR/payroll tinjau bersama #350 (nilai filter field `personal`).

### 4. Panel samping
Metadata `panels[]` hanya berisi panel yang (a) didukung model dan (b) permission panelnya dimiliki user; setiap
panel memanggil endpoint miliknya sendiri yang **tetap memeriksa akses sendiri** (metadata hanya petunjuk UI):
| Panel | Syarat model | Endpoint |
|---|---|---|
| Riwayat (audit) | selalu (BaseRecord diaudit, ADR 0010) | `GET /audit/records/{entity_type}/{id}` (PR #98; tersembunyi sampai merged) |
| Lampiran | `__attachment_parent__` terdaftar (ADR 0009) | `GET /attachments?parent_model=&parent_id=` |
| Approval | `__approval__` (ADR 0018) | endpoint instans approval per `document_type` + `id` |
| Komentar | chatter (§7.11, belum ada) | — (panel tidak dikirim sampai modulnya ada) |
`entity_type` audit dan `document_type` approval ikut di `endpoints` agar frontend tidak menebak pemetaan. Redaksi
`__audit_redact__` tetap dilakukan server audit; metadata tidak mengubahnya.

### 5. Form & workflow
Form memuat record lewat `GET endpoints.base/{id}` (ETag `version`), menyimpan lewat `PATCH` + `If-Match`
(optimistic locking yang ada); error 422 per field dipetakan ke input lewat `loc` (termasuk `custom_fields.<key>`
ADR 0014). Status bar dari `workflow.states`; tombol = `workflow.actions` yang lolos filter permission **dan** `from`
cocok dengan status record. Aksi memanggil `POST endpoints.base/{id}/<endpoint>`; server tetap memvalidasi transisi.
Autosave draft (CORE-UX-03, `records/drafts.ts`) untuk setiap form yang boleh disimpan, ke `sessionStorage` dengan kunci
`user:tenant:company:model:id`. Tidak ada yang masuk `localStorage` atau cache offline:
- Yang disimpan hanya isian yang diubah pengguna dan versi record-nya, bukan salinan record. Saat form dibuka lagi, sisanya
  mengikuti data terbaru; pengguna diberi tahu isian mana yang dikembalikan dan bila versinya sudah berubah.
- Kolom redaksi (`exportable: false`, mis. NPWP) dan data pribadi (`personal: true`) tidak pernah ditulis. Draf hanya
  mencatat nama field-nya, supaya pengguna diberi tahu isian mana yang harus diketik lagi. Draf yang lebih tua dari tandanya
  dibersihkan saat formnya dibuka.
- Dibuang setelah server menerima simpanan, saat Batal atau "Buang isian", saat logout, dan saat pengguna lain masuk di tab
  yang sama. Sesi yang berakhir sendiri tidak membuangnya, supaya isian kembali setelah masuk lagi.
- Batas: logout hanya membersihkan tab itu. Tab lain yang masih terbuka menyimpan drafnya sampai ditutup atau pengguna lain
  masuk di sana. Browser dapat menulis `sessionStorage` ke disk dan memulihkannya saat tab yang tertutup dibuka lagi.

### 6. Keamanan
- **Metadata bukan otorisasi.** Setiap endpoint data/aksi/panel tetap ber-`require_permission` (+ `require_module`)
  dan scope `DataScope` dari repository. Menyembunyikan tombol/field di UI tidak pernah menjadi satu-satunya kontrol.
- **Tanpa kebocoran field lewat query:** whitelist filter/sort/group/q dihitung dari metadata **yang sudah difilter
  per user** (fungsi yang sama dengan endpoint meta), sehingga field yang tak boleh dibaca tidak bisa dipakai sebagai
  oracle (mis. sort berdasarkan `cost` tersembunyi). Error tunggal `list.field_not_allowed` (§3). Export (ADR 0015)
  wajib memakai whitelist kolom yang sama.
- **Field-level permission (`read_perm`/`write_perm`) di fase ini hanya boleh menunjuk kode permission yang sudah
  terdaftar** dan hanya dipakai untuk penyaringan metadata + whitelist query — **bukan** mekanisme field-level
  security baru. Redaksi nilai di respons berdasarkan role (CORE-IAM-09, P2) **tidak** termasuk ADR ini; sampai itu
  ada, field sensitif cukup tidak dimasukkan ke skema `Read` atau ditaruh di endpoint terpisah ber-permission.
- **Rute baru wajib `IsolationSpec`** (`tests/isolation/harness.py`), tanpa `EXEMPT`: `GET /meta/models/{key}`
  (tenant B tidak melihat definisi custom field tenant A; tanpa permission `view` → 404 identik) dan setiap endpoint
  list yang mengadopsi grammar. Penanda `member` sebenarnya boleh `EXEMPT`; di sini **sengaja tidak** karena
  respons memuat data tenant (definisi custom field). Bila runner belum mendukung rute `member` dengan permission
  entitas (kasus "tanpa permission" = 404, bukan 403), harness diperluas — perubahan test, bukan model keamanan.
- Input query dibatasi (panjang `q`, jumlah `in`, jumlah sort, `page_size`) dan selalu terparameter; tidak ada nama
  kolom dari input yang masuk SQL tanpa lewat whitelist.

### 7. Gerbang PO
ADR ini **tidak menyentuh gerbang PO**: tidak mengubah auth, RLS, enkripsi, format/registry permission, perilaku
`require_permission`/`require_member`/`DataScope`, dan tidak menambah migrasi destruktif, biaya, atau pihak ketiga.
Cek permission entitas di service endpoint meta memakai kode yang sudah terdaftar (pola Recycle Bin) dan hanya
mempersempit akses. **Yang akan menyentuh gerbang** (di luar ADR ini, wajib issue `needs-po`): field-level security dengan redaksi nilai per role (CORE-IAM-09),
permission baru per field, atau endpoint CRUD generik `/data/{model}` dengan otorisasi dinamis untuk tulis.

## Rencana implementasi (issue lanjutan)
1. **UI-META-1 — Deklarasi `__ui__` & penurunan metadata (backend, tanpa rute).** `ModelUI/FieldUI/WorkflowUI`,
   derivasi dari SQLAlchemy + Pydantic + manifest + `ApprovalSpec`, registry, meta-test §1; diterapkan ke
   `org.company/branch/warehouse`. *AC:* `build_meta("org.company", permissions)` menghasilkan JSON yang divalidasi
   terhadap tipe `ModelMeta` (snapshot test); meta-test merah untuk field di luar `Read`, kolom sortable tanpa indeks,
   kunci i18n hilang, dan kolom redaksi yang searchable.
2. **UI-META-2 — `GET /api/v1/meta/models/{key}` + ETag + gabungan dynamic fields.** *AC:* aksi/field tanpa izin
   tidak ada di respons; key tak dikenal = modul nonaktif = tanpa izin (404 identik, body sama); 304 dengan
   `If-None-Match`; ETag berubah saat permission/company/definisi custom field berubah; `IsolationSpec` lulus;
   port `CustomFieldSource` no-op tanpa PR #82, tergabung dengan PR #82.
3. **UI-META-3 — Grammar list standar di framework + adopsi org.** `ListParams`, `apply_list_query`, `group_by`
   counts, `total_exact`; endpoint list org memakainya. *AC:* sort/filter/group/q atas field non-whitelist atau
   tersembunyi → 422 `list.field_not_allowed` yang identik; paging deterministik (tie-breaker `id`); test 10 ribu
   baris: halaman pertama & ke-100 < 300 ms di CI DB, EXPLAIN memakai indeks `(tenant_id, …)`; scope & soft delete
   tetap; `IsolationSpec` rute org tetap lulus.
4. **UI-META-4 — Frontend: sumber metadata & data dari API.** `ApiMetaSource` (cache memori, ETag), `ApiListDataSource`
   (grammar §3, window halaman virtualized), Lookup ke endpoint target, label `cf.*`; halaman Company/Branch/Warehouse
   memakai `ListView/FormView`, demo tetap untuk Storybook/test. *AC:* daftar 10 ribu baris (mock server) scroll
   tanpa lag (< 50 node baris di DOM, ≤ 10 halaman di memori); tipe field tak dikenal → teks read-only; ganti company
   memuat ulang metadata; e2e: user tanpa `edit` tidak melihat tombol simpan dan server tetap menolak PATCH (403).
5. **UI-META-5 — Panel samping & aksi workflow.** Panel riwayat/lampiran/approval dari `panels[]`, status bar &
   tombol dari `workflow`, konfirmasi aksi `risky`, autosave draft `sessionStorage`. *AC:* panel tanpa izin tidak
   dirender dan endpoint panel tetap 403/404 bila dipanggil langsung; panel audit tersembunyi bila PR #98 belum ada;
   approval: dokumen `pending` menampilkan aksi approve hanya untuk approver; draft terhapus saat logout.

Ditunda (issue terpisah): saved view di backend (pribadi/bersama), aksi massal berbasis filter, keyset pagination,
indeks metadata `GET /meta/models`, field-level security CORE-IAM-09 (`needs-po`), komentar/chatter (§7.11).

## Konsekuensi
Menambah halaman standar untuk model baru = `__ui__` (umumnya < 15 baris) + skema `Read/Create/Update` yang memang
sudah wajib + endpoint modul yang memakai `apply_list_query`. Metadata dan whitelist query berasal dari fungsi yang
sama, sehingga UI dan server tidak bisa menyimpang. Biaya: setiap endpoint list modul harus diadopsi satu per satu
(tidak otomatis seperti CRUD generik), dan label i18n harus dijaga di katalog frontend (dibantu meta-test).

## Alternatif
- **Metadata statis di frontend** (status quo `meta.ts`) — ditolak: duplikasi, tidak tahu permission/dynamic field.
- **CRUD generik `/data/{model}`** — ditolak: melewati service/hook bisnis, otorisasi dinamis untuk tulis (gerbang
  PO), satu permukaan serangan lebar, `IsolationSpec` tidak bisa spesifik per model.
- **Metadata ditulis manual penuh di manifest** — ditolak: duplikasi tipe/required dengan SQLAlchemy/Pydantic dan
  rawan drift; manifest tetap untuk modul/menu saja.
- **Menurunkan dari OpenAPI di frontend** — ditolak: tidak memuat permission per user, workflow, kapabilitas
  filter/sort, maupun dynamic field per company.
- **Kapabilitas query default aktif untuk semua kolom** — ditolak: oracle field tersembunyi dan sort tanpa indeks.
- **Cache metadata bersama (Redis/CDN)** — ditolak untuk v1: respons bergantung permission & company; risiko salah
  kunci cache > manfaat untuk payload kecil.
