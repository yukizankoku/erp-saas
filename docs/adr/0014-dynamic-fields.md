# 0014 — Dynamic fields (CORE-DYN-01..05)

**Status:** Diusulkan (5 Des 2026) · **Rujukan:** issue #14 (P1-13), PRD §7.8, ADR 0004, 0008, 0009, 0010, 0012
(migrasi `0013`, `down_revision = "0017"` — disambung ulang 19 Des setelah 0012, 0014–0017 merged. HTTP API menunggu PR #74)

## Konteks
Admin tenant perlu menambah field kustom ke model yang diizinkan tanpa DDL, per tenant atau per company. Nilai
disimpan di `custom_fields JSONB` (sudah ada di `BaseRecord`), divalidasi di service, terlihat sesuai role, dan dapat
difilter dengan indeks. Risiko: kebocoran lintas tenant, relasi sebagai oracle keberadaan, DDL dari runtime.

## Keputusan
1. **Identitas model target** = kunci `<modul>.<entitas>` yang sama dengan `parent_model` lampiran (mis. `org.company`).
   `app/framework/custom_fields/registry.py`: `CustomizableRegistry.register(key, model, repository)`; model ikut
   mendeklarasikan `__custom_fields_model__ = "org.company"`. Deny-by-default: key tak terdaftar → `custom_field.model_invalid`
   (422). Tahap ini: `org.company`, `org.branch`, `org.warehouse`. Meta-test: setiap model ber-`__custom_fields_model__`
   terdaftar dan punya indeks GIN §6; model lain wajib `custom_fields = {}` (repository menolak isian, §8).
2. **Tabel `custom_field_definitions`** (`BaseRecord`, RLS FORCE via `enable_tenant_rls`, `app_runtime` SELECT/INSERT/
   UPDATE tanpa DELETE — dicabut ulang idempoten di `infra/sql/app_runtime.sql`):
   `company_id` NULL (`tenant_fk("companies", RESTRICT)`), `model_key` VARCHAR(64), `field_key` VARCHAR(40)
   CHECK `^[a-z][a-z0-9_]{0,39}$`, `field_type` VARCHAR(16) CHECK ∈ {`text`,`integer`,`decimal`,`money`,`date`,
   `datetime`,`boolean`,`choice`,`multi_choice`,`relation`,`file`}, `label` JSONB (`{"id": .., "en": ..}`, `id` wajib,
   ≤ 120 karakter), `help_text` JSONB default `{}`, `required` BOOL, `default_value` JSONB NULL, `config` JSONB
   (aturan per tipe §4: batas, `options`, `target_model`, `scale`, `currency`), `filterable` BOOL, `tab` / `section`
   VARCHAR(64) NULL, `sort_order` INT, `visible_role_ids` UUID[] NULL, `editable_role_ids` UUID[] NULL, `active` BOOL.
   Unik `(tenant_id, model_key, field_key, company_id) NULLS NOT DISTINCT WHERE deleted_at IS NULL`; indeks
   `(tenant_id, model_key)`. Audit otomatis (ADR 0010). `model_key`, `field_key`, `company_id`, `field_type` **immutable**.
3. **Tenant vs company.** Definisi efektif untuk record ber-company C = definisi tenant (`company_id IS NULL`) ∪ definisi
   C; definisi company dengan `field_key` sama **meng-override** properti tampilan/aturan (label, required, default,
   config, posisi, visibilitas, filterable) tetapi `field_type` dan `target_model` wajib sama (`custom_field.type_mismatch`
   409) — satu key JSONB selalu satu tipe dalam tenant, sehingga filter/indeks konsisten. Model tanpa kolom
   `company_id` hanya menerima definisi tenant. Definisi company harus dalam scope tulis admin (`row_in_scope`).
   Batas: ≤ 100 definisi aktif per level — tenant dan tiap company dihitung terpisah — per `model_key`; dicek di bawah
   `pg_advisory_xact_lock(tenant, model_key)` bersama cek override.
4. **Representasi nilai JSONB** (selalu dinormalisasi service; bentuk kanonik = syarat filter `@>` §6):
   `text` string (trim, `max_length` ≤ 4000, default 255; tanpa regex bebas — ReDoS; `min_length` saja) ·
   `integer` angka JSON bulat int64 (bool ditolak) · `decimal` **string** kanonik dengan skala tetap definisi
   (`scale` 0..6, `"12.50"`; input string/angka, tanpa float) · `money` `{"amount": "1500.00", "currency": "IDR"}`
   (amount string, skala definisi default 2; `currency` ISO 4217 — tetap dari `config.currency` bila diisi) ·
   `date` `"YYYY-MM-DD"` · `datetime` `"YYYY-MM-DDTHH:MM:SSZ"` (input wajib ber-zona, disimpan UTC, presisi detik) ·
   `boolean` `true/false` · `choice` string `value` opsi · `multi_choice` array unik terurut (≤ 50) ·
   `relation` string UUID · `file` string UUID lampiran. Opsi: ≤ 200, `value` `^[a-z0-9_]{1,64}$`, label multi-bahasa;
   min/max untuk angka/tanggal di `config`. Ukuran `custom_fields` terserialisasi ≤ 16 KB per record.
5. **Validasi & error per field** (`CustomFieldService.prepare_write(model_key, company_id, incoming, existing, access)`):
   semantik patch (key dikirim = ganti, `null` = hapus), default diterapkan saat create untuk key absen,
   `required` dicek pada **setiap** tulis untuk field yang terlihat dan dapat diedit actor (termasuk record lama —
   menandai field wajib dapat memblokir edit sampai diisi). Key tak dikenal / nonaktif / tak terlihat / tak dapat diedit
   → `custom_field.unknown` (sama, tanpa oracle). Nilai tersimpan yang tak dikirim tidak divalidasi ulang. Semua temuan
   dikumpulkan dalam satu `CustomFieldsInvalid` (422, kode `custom_field.invalid`) dengan ekstensi
   `errors: [{"loc": ["custom_fields", "<key>"], "code": .., "msg": ..}]`; kode item: `required`, `type`,
   `min_length`, `max_length`, `min`, `max`, `scale`, `choice`, `currency`, `reference_invalid`, `unknown`, `too_large`.
   Pesan id/en di `_MESSAGES`; nilai input tidak pernah dipantulkan. `ProblemError` mendapat atribut opsional `errors`.
6. **Indeks & filter:** **satu indeks GIN `jsonb_path_ops` per tabel customizable**, statis di migrasi
   (`ix_<tabel>_custom_fields`, `USING gin (custom_fields jsonb_path_ops)`), bukan expression index per definisi.
   Filter `filter[cf.<key>][eq|in|contains]` hanya untuk field `filterable` + terlihat (lainnya `custom_field.not_filterable`
   422), diterjemahkan ke `custom_fields @> :doc` (`in` = OR beberapa `@>` → BitmapOr; `contains` untuk multi_choice
   `{"k": ["a"]}`); nilai filter dinormalisasi dengan aturan §4 agar cocok bentuk kanonik (batas/opsi tidak
   dicek, supaya nilai lama tetap dapat dicari). `eq` ditolak untuk `multi_choice` (pakai `contains`). Filter rentang (`gt/lt/between`)
   dan teks parsial **ditunda** (tak terindeks oleh `jsonb_path_ops`). Flag `filterable` = kontrol eksposur API/UI, bukan
   pembuatan indeks. Test EXPLAIN membuktikan indeks pada koneksi owner/superuser (melewati RLS, `enable_seqscan = off`)
   untuk kriteria filter yang sama, memuat `Bitmap Index Scan on ix_companies_custom_fields`; test terpisah (role
   aplikasi di bawah RLS) membuktikan hasil filter tepat dan ter-scope tenant.
   **Temuan implementasi (PostgreSQL 16/17):** di tabel ber-RLS planner hanya boleh memakai kondisi indeks yang
   *leakproof* (kuenya dievaluasi sebelum policy). `jsonb_contains` (`@>`) **bukan** leakproof, jadi di bawah RLS GIN
   tidak dipakai role aplikasi: planner memakai indeks tenant lalu menyaring `@>`. Ini **diterima**: tabel org
   (company/branch/warehouse) kecil per tenant. Migrasi tidak mengubah sifat fungsi bawaan. Opsi masa depan untuk model
   besar: (a) bootstrap superuser `ALTER FUNCTION pg_catalog.jsonb_contains(jsonb, jsonb) LEAKPROOF` (butuh penerimaan
   risiko PO; tak tersedia di Postgres terkelola tanpa superuser), atau (b) kolom tergenerate/tabel proyeksi dengan
   operator leakproof (mis. `texteq`) dan indeks btree.
   **Filter tanpa company terpilih** hanya memakai definisi tenant; bila ada override company yang menonaktifkan,
   menyembunyikan, atau menutup `filterable` untuk key itu, filter ditolak `custom_field.not_filterable` (tanpa oracle).
   Nilai filter dibatasi: text ≤ 4000 karakter, choice ≤ 64.
7. **Visibilitas per role:** `visible_role_ids` NULL = semua; selain itu irisan dengan role member (Owner `grants_all`
   melihat semua). `AccessContext` mendapat `role_ids: frozenset[UUID]` dan `grants_all: bool` (diisi query grant yang sudah ada;
   framework hanya bergantung pada protocol `FieldAudience`, bukan `AccessContext`).
   `editable_role_ids` NULL = siapa pun yang boleh mengedit record. Diterapkan saat serialisasi
   (`CustomFieldService.serialize`, async karena memeriksa relasi; membuang key tak terlihat **dan** key tanpa definisi aktif), validasi tulis (§5),
   filter (§6), dan kelak export. Update hanya menggabungkan key yang dikirim → nilai field tersembunyi dipertahankan.
   Role id usang (role terhapus) diabaikan. Catatan: diff audit `custom_fields` utuh bagi pemegang `core.audit.view`, kecuali key bertanda data pribadi (§14).
8. **Penjaga tulis:** `TenantRepository._check_values` menerima `custom_fields` hanya bertipe `ValidatedCustomFields`
   (mapping beku hasil `prepare_write`) dan hanya untuk model terdaftar; dict mentah → `ValueError` (bug kode).
9. **Relasi:** `config.target_model` wajib key terdaftar di registry §1. Nilai dimuat batch lewat repository target
   (tenant + `scope_criteria` + `deleted_at IS NULL`); bila record dan target sama-sama punya company, harus sama (company sebuah `org.company` adalah id-nya sendiri, jadi company A tak dapat merelasikan company B; saat create, target ber-company ditolak).
   Tak ada / tenant lain / di luar scope / terhapus → `reference_invalid` identik (tanpa oracle). Tanpa FK DB
   (polimorfik, seperti lampiran) → relasi bisa menggantung setelah target dihapus; serialisasi mengembalikan
   `null` untuk target yang tak terlihat actor.
10. **File:** nilai = id `attachments` dengan `status = ready`, tak terhapus, dan `parent_model/parent_id` = record ini
   (akses mengikuti ADR 0009). Karena lampiran butuh induk yang ada, field `file` hanya bisa diisi pada update;
   `required` tidak diizinkan untuk tipe `file` (P1). Satu berkas per field.
11. **Perubahan definisi:** `field_type`/key immutable — ganti tipe = buat field baru (migrasi data ditunda).
   Hapus = soft delete; nilai tetap di JSONB tetapi tak diserialisasi/difilter; `field_key` terhapus **dicadangkan**
   untuk model itu: membuat ulang dengan tipe sama memulihkan data, tipe beda → `custom_field.key_reserved` 409.
   Opsi dihapus: nilai lama tetap tersimpan dan diserialisasi apa adanya; tulis ulang key itu wajib valid.
   Default/aturan baru tidak di-backfill. Pembersihan nilai yatim = job, ditunda.
12. **Metadata:** `CustomFieldService.describe(model_key, company_id, access)` → daftar efektif terurut
   (`tab`, `section`, `sort_order`, `field_key`) berisi key, tipe, label & bantuan semua bahasa, required, default,
   config, filterable, editable. Definisi dimuat sekali per (model, company) per sesi (`session.info`).
13. **Permission** (`app/modules/fields/permissions.py`, modul core `fields`): `core.fields.view` (lihat konfigurasi
    definisi, termasuk role visibilitas) dan `core.fields.configure` (buat/ubah/hapus). Membaca metadata untuk form
    dan menulis nilai mengikuti permission model induk; tidak ada permission per field.
14. **Pengaturan lewat API (#318):** `/api/v1/fields/*` di modul `fields`.
    - Jenis data yang tampil dan bisa diatur: yang boleh dilihat pemanggil (`<model>.view`) dan modulnya aktif. Target
      relasi mengikuti aturan yang sama.
    - **Field yang dibatasi:** hanya Owner atau pemegang role yang boleh **mengisi** field itu yang bisa mengubah,
      menghapus, atau menghitung pemakaiannya (`custom_field.restricted`, 403). Membuat atau mengaktifkan lagi definisi
      memeriksa semua definisi dengan key itu di seluruh tenant, ditambah definisi terhapus terakhir di tiap level
      (tenant atau perusahaan) yang tidak punya lagi. Tanpa ini pemegang `core.fields.configure` bisa membuka nilai
      yang disembunyikan darinya. Penjaga memakai baris yang dibaca ulang setelah kunci tulis.
      Diterima: penolakan itu memberi tahu bahwa key-nya ada di perusahaan di luar scope, bukan isinya.
    - Definisi satu perusahaan butuh scope **penuh** perusahaan itu; scope cabang/gudang tidak cukup.
    - Role yang disebut harus ada, juga saat definisi lama diaktifkan lagi (barisnya terkunci selama disimpan).
    - **Data pribadi (`personal`):** nilainya ditulis `[redacted]` di log audit. Tanda pada satu definisi berlaku untuk
      key itu di seluruh tenant dan tetap berlaku setelah definisinya nonaktif atau dihapus. Key yang nilainya tidak
      berubah tidak muncul di diff, jadi `[redacted]` selalu berarti berubah, diisi, atau dikosongkan. Baris audit yang
      ditulis **sebelum** field ditandai tidak ikut tersamar (audit tidak bisa diubah). Tandanya satu arah: tidak bisa
      dilepas. `default_value` tetap tercatat, karena sama untuk semua data dan bukan milik seseorang.
    - Sebelum menghapus, `GET /definitions/{id}/usage` menghitung data aktif yang terisi, dalam scope pemanggil.
      Ditolak bila key itu dibatasi untuk pemanggil di salah satu definisinya.
    - Syarat alur persetujuan pada field yang dibatasi hanya boleh dibuat oleh yang boleh melihatnya, dan nilai field
      kustom tidak disalin ke pengajuan (ADR 0018 §2-3, #330).
    - Diterima: nilai pembanding yang diketik pengatur alur di syarat persetujuan (mis. `custom.nik eq ...`) tercatat
      di audit alur, karena itu pengaturan alur, bukan salinan data.
    - Batas per level: 100 definisi aktif dan 200 termasuk yang nonaktif.

## Konsekuensi
- Tanpa DDL dari runtime: `app_runtime` tetap DML saja; model customizable baru cukup migrasi indeks GIN + registrasi.
- GIN satu tabel mengindeks semua key (termasuk non-filterable): biaya tulis/ruang naik moderat; tanpa `tenant_id`
  di indeks (tanpa `btree_gin` — extension butuh owner) planner memakai BitmapAnd dengan indeks tenant + recheck RLS.
- Filter rentang/sort pada field kustom belum terindeks; bila perlu kelak: expression index terkelola platform via migrasi
  (bukan per tenant).
- Menandai field `required` pada data lama memaksa pengisian di edit berikutnya (disengaja, konsisten).

## Ditunda
Endpoint HTTP definisi/metadata & filter (menunggu PR #74), UI form/list/filter, import/export (CORE-IMX-06),
print-out & report builder, filter rentang/teks + sort, relasi multi-nilai, multi-file, migrasi tipe & pembersihan
nilai yatim, formula & tampil kondisional (CORE-DYN-06, P3), regex validasi.

## Alternatif
Expression/partial index per definisi lewat DDL runtime (ditolak: butuh hak DDL `app_runtime` = perubahan model
keamanan, ledakan indeks per tenant, lock tabel); tabel EAV (ditolak: join berat, PRD menetapkan JSONB);
float untuk desimal/uang (ditolak: presisi); GIN `jsonb_ops` default (lebih besar, operator key-exists tak dibutuhkan).

## Catatan implementasi (penyimpangan kecil dari teks di atas)
- Berkas tipe bernama `field_types.py` (bukan `types.py`: menimpa modul stdlib `types` saat dijalankan dari folder itu);
  `visibility.py` (protocol `FieldAudience`) dan `validated.py` (`ValidatedCustomFields`, subclass `dict` beku;
  `ValidatedCustomFields.trusted()` hanya untuk service/test) ditambahkan.
- `prepare_write(..., *, record_id=None)`: `record_id` dibutuhkan untuk nilai `file` (lampiran harus milik record).
- Guard repository (§8) memakai atribut model `__custom_fields_model__` (bukan lookup registry, agar framework tak
  melingkar): model ber-atribut wajib `ValidatedCustomFields` (dict mentah, termasuk `{}`, → `ValueError`); model tanpa
  atribut hanya menerima `{}`. Model uji integrasi (`Item`, `AuditProbe`) mendeklarasikan atribut itu.
- Kode error definisi: `custom_field.definition_invalid` (422, config/label/default/target tak valid, `file` + `required`),
  `custom_field.limit_exceeded` (422, > 100 aktif per model), `custom_field.model_invalid` (422); duplikat definisi aktif
  `(model, key, company)` → `org.code_conflict` (409) yang sudah ada. Pesan per field di `_MESSAGES["custom_field.item.<kode>"]`;
  `ProblemError.errors` + `item_message_prefix` dirender `problem_response` menurut `Accept-Language`.
- Otorisasi tulis definisi: `permissions` (dari `AccessContext`) wajib memuat `core.fields.configure`; definisi tenant
  butuh `DataScope.all` (`scope.denied`), definisi company butuh scope penuh company itu (`company.access_denied`).
- Service org: `create/update(data, ..., access=None)`; nilai dibawa `data.custom_fields`. Tanpa `access` penulisan sistem
  tidak boleh membawa `custom_fields` (`ValueError`) dan default/required tidak diterapkan. `org.company` tak punya
  `company_id`, jadi hanya definisi tenant.
- HTTP org (#231): `POST`/`PATCH` menerima `custom_fields: {<key tanpa cf.>: nilai}` dengan semantik patch §5 dan selalu
  meneruskan `access`, jadi `required` berlaku pada setiap tulis lewat API. Bentuk key (1–64 karakter, tanpa NUL/surrogate)
  dicek schema (`request.invalid`), isinya oleh `prepare_write`. Versi `If-Match` dicek sebelum validasi nilai (409
  mendahului 422) karena nilai lama digabung pada versi itu. Teks ber-NUL/surrogate → item `type`.
  Scope tulis dicek sebelum aturan field (403 mendahului 422) agar pemanggil di luar scope tidak melihat key wajib.
- Diterima (review security #231, tingkat rendah): (1) relasi ke target yang tak terlihat dibaca `null`; klien yang
  mengirim balik `null` menghapusnya (§5), jadi klien hanya mengirim key yang diubah pengguna. (2) `too_large` dihitung
  dari seluruh nilai record, jadi pemanggil bisa menebak **panjang** nilai yang tersembunyi baginya, bukan isinya.
- Definisi company di luar scope actor tak terlihat (get/list/update/delete → `record.not_found`; izin dicek lebih dulu).
- Definisi company dengan `active=False` menonaktifkan key itu untuk company tersebut (override).

## Rencana implementasi (backend)
1. Migrasi `migrations/versions/20261205_0013_custom_fields.py`: tabel §2 + `enable_tenant_rls` + grants; GIN pada
   `companies`, `branches`, `warehouses`; `infra/sql/app_runtime.sql` (REVOKE DELETE/TRUNCATE).
2. `app/framework/custom_fields/`: `models.py`, `registry.py`, `types.py` (normalizer/validator per tipe), `errors.py`,
   `service.py` (definisi CRUD + `prepare_write`/`serialize`/`describe`), `filters.py` (`custom_filter_criteria`).
3. `app/framework/errors.py` (`errors` ekstensi + kode), `repository.py` (§8), `app/modules/iam/access.py` (`role_ids`).
4. `app/modules/fields/{__init__,manifest,permissions}.py` + baris di `MANIFESTS`; `app/modules/org/custom_fields.py`
   (registrasi), atribut model + `Index` GIN di `org/models.py`, `org/services.py` memakai `prepare_write`.
5. Test: validasi per tipe & pesan per field; isolasi tenant A/B (definisi & nilai, RLS); override company; visibilitas
   role; relasi lintas tenant/scope = `reference_invalid`; key dicadangkan; EXPLAIN memakai `ix_companies_custom_fields`;
   meta-test registry ↔ indeks.
