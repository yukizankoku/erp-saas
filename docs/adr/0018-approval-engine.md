# ADR 0018 — Approval engine v1 (bagian A: skema, engine, hook Record Framework)

**Status:** Diusulkan · **Kebutuhan:** CORE-APV-01..05, 07 (PRD §7.9; "Hook approval" §7.0) · **Issue:** #16
(nomor 0014/0015 dipakai PR terbuka)

## Konteks
Banyak dokumen (PR, PO, kas keluar, jurnal manual, cuti, ...) butuh persetujuan berjenjang (level 1..n) dan
bercabang (jalur ditentukan nominal/company/branch/departemen/kategori/dynamic field). Alur berjalan memakai
versi definisi saat diajukan (APV-07); dokumen terkunci selama menunggu (APV-05). Belum ada modul HR
(jabatan/atasan) dan belum ada modul dokumen pertama (PO). Pola dasar: BaseRecord + RLS + FK komposit
(0004), RBAC/scope (0008), audit `record_event` (0010), kunci baris `FOR UPDATE` (0011), manifest (0012),
`notify()` (0017).

## Keputusan

### 1. Lokasi kode
- `app/framework/approval.py` — hook generik (tanpa impor modul): `ApprovalSpec`, registry `document_type →
  model`, `approval_status_column()`, `ensure_not_approval_locked(record)`, listener `before_flush`.
- `app/modules/approval/` — `models.py`, `conditions.py` (evaluator murni), `resolvers.py` (approver),
  `repositories.py`, `service.py` (`ApprovalService`), `events.py` (jenis notifikasi), `errors.py`,
  `permissions.py`, `manifest.py`. Tanpa `controllers.py` di bagian A.

### 2. Skema (migrasi `0017`, `down_revision = "0016"`)
Semua tabel `BaseRecord` + `enable_tenant_rls` (ENABLE + FORCE, kebijakan standar), FK komposit
`tenant_fk(...)` antar-tabel, status `String` + `CHECK` (tanpa ENUM), unique parsial `WHERE deleted_at IS NULL`.

| Tabel | Kolom inti | `app_runtime` |
|---|---|---|
| `approval_flows` | `document_type` (mis. `purchasing.purchase_order`), `company_id` NULL (NULL = semua company; FK komposit `companies`), `name`, `is_active`. Unik `(tenant_id, document_type, COALESCE(company_id, nil-uuid))` | SELECT, INSERT, UPDATE |
| `approval_flow_versions` | `flow_id`, `version_no` (unik per flow), `status` `draft\|published\|retired`, `published_at`, `published_by` | SELECT, INSERT, UPDATE |
| `approval_flow_routes` | `version_id`, `priority` (unik per versi; kecil = dievaluasi dulu), `name`, `condition` JSONB NULL (NULL = jalur default; maks satu per versi) | SELECT, INSERT, UPDATE |
| `approval_flow_levels` | `route_id`, `level_no` (1..n unik per route, tanpa lubang — dicek saat publish), `name`, `approver_type` `user\|role\|position\|supervisor`, `approver_membership_id` (FK komposit `iam_memberships`), `approver_role_id` (FK komposit `iam_roles`, RESTRICT), `approver_ref` (kode jabatan / kedalaman atasan `1\|2`). CHECK: tepat satu sumber sesuai `approver_type` | SELECT, INSERT, UPDATE |
| `approval_requests` (instance) | `document_type`, `document_id`, `company_id`, `flow_version_id` (FK RESTRICT), `route_id`, `status` `pending\|approved\|rejected\|returned\|cancelled`, `current_level`, `level_count`, `submitted_by`, `submitted_at`, `decided_at`, `context_snapshot` JSONB, `route_snapshot` JSONB. Unik parsial `(tenant_id, document_type, document_id) WHERE status = 'pending' AND deleted_at IS NULL` | SELECT, INSERT, UPDATE |
| `approval_actions` (log) | `request_id`, `level_no` NULL, `action` `submit\|approve\|reject\|return\|comment\|cancel`, `actor_user_id`, `comment` TEXT (≤ 2000), `idempotency_key` UUID NULL (unik parsial `(tenant_id, idempotency_key)`) | **SELECT, INSERT** (append-only) |

- Tanpa DELETE/TRUNCATE untuk semua tabel (soft delete; `infra/sql/app_runtime.sql` mencabut ulang).
  `approval_requests` & `approval_actions`: `__purge_exempt__ = True` (bukti persetujuan) dan tidak punya jalur
  soft delete di service. `approval_actions` `__audit_disabled__` (sudah log; audit lewat `record_event` §7).
- **Satu jenjang = satu approver-spec** (paralel semua/mayoritas = APV-08, P2). Approver `role` → **salah satu**
  pemegang role cukup.
- **Versi immutable setelah `published`:** service menolak ubah route/level versi terbit (409
  `approval.version_immutable`); ubah alur = buat versi `draft` baru (salin dari terbit terakhir) → publish →
  versi lama `retired`. Satu versi `published` per flow (unik parsial `WHERE status = 'published'`).
- **Pembekuan (APV-07):** saat submit, route terpilih disalin ke `approval_requests.route_snapshot`
  (`[{level_no, name, approver_type, membership_id|role_id|ref}]`) + nilai konteks yang dievaluasi ke
  `context_snapshot`. Engine **hanya membaca snapshot** untuk instance berjalan, sehingga perubahan definisi
  (bahkan perbaikan langsung di DB) tidak memengaruhinya. FK `flow_version_id` RESTRICT menjaga jejak.
  `context_snapshot` tidak ikut ke log audit. Nilai `custom.*` **tidak disalin** ke sana: bisa data pribadi atau field
  yang dibatasi role, sedangkan pengajuan tidak pernah di-purge (ADR 0014 §14, #330). Jalur yang terpilih tetap
  tercatat di `route_id`. Baris lama yang masih memuatnya tidak dikirim API.

### 3. Kondisi cabang — JSON terstruktur, bukan ekspresi
Divalidasi Pydantic (`extra="forbid"`) saat simpan & publish; dievaluasi oleh fungsi murni Python:
```json
{"all": [{"field": "amount", "op": "gt", "value": "50000000"},
         {"any": [{"field": "branch_id", "op": "in", "value": ["<uuid>"]},
                  {"field": "custom.cost_center", "op": "eq", "value": "OPS"}]}]}
```
- Node: `all` | `any` (daftar 1..20) | `not` | predikat `{field, op, value}`; kedalaman ≤ 4, total predikat ≤ 50.
- Operator whitelist: `eq ne gt gte lt lte in not_in between is_empty contains_any`.
- Field whitelist + tipe: `amount` (Decimal, nilai dikirim sebagai string — tanpa float), `company_id`,
  `branch_id`, `department_id` (UUID), `category_ids` (daftar UUID; `contains_any`), `custom.<key>` (tipe
  diambil dari definisi dynamic field bila sudah ada; sampai itu, string/Decimal/bool literal). Operator tak
  cocok dengan tipe → 422 saat publish. Saat evaluasi, field tak tersedia/NULL → predikat `false` (kecuali
  `is_empty`), tidak pernah exception.
- **Field kustom yang dibatasi role (#330):** jalur yang terpilih membocorkan nilai field di syaratnya. Syarat baru atau
  yang diubah ditolak (422 `approval.condition_restricted`) bila pembuatnya tidak boleh melihat field itu di salah
  satu definisinya, di company mana pun dan termasuk definisi terhapus terakhir (aturan yang sama dengan ADR 0014 §14).
  Menerbitkan juga ditolak bila drafnya memuat syarat seperti itu yang belum ada di versi terbit. Syarat buatan orang
  lain yang sudah terbit boleh dipertahankan. Syarat pada field yang belum pernah didefinisikan ditolak
  (`approval.condition_invalid`), supaya tidak ditanam sebelum field itu dibuat dan dibatasi. Syarat yang dibuat
  sebelum field dibatasi tetap berlaku; yang membatasi diberi tahu nama alur terbit yang memakainya (`flows` di
  `/fields/definitions/{id}/usage`, #410). Pembaca alur tanpa izin kelola tidak menerima isi syarat pada field yang
  tertutup baginya atau yang definisinya sudah hilang, hanya `condition_hidden: true`.
  Pemegang `core.audit.view` tetap melihatnya di log audit, sama seperti nilai field-nya (ADR 0014 §7).
  Pengajuan dari sebelum #330 bisa memuat salinan `custom.*` di `context_snapshot`. Aplikasi belum pernah dirilis, jadi
  tidak dibuatkan migrasi penghapusan; pastikan tidak ada baris seperti itu di produksi sebelum rilis pertama.
- Pemilihan jalur: route berurutan `priority` naik, kondisi pertama yang benar menang; route default terakhir.
- Flow dipilih: flow aktif untuk `(document_type, company dokumen)` lebih dulu, lalu `company_id IS NULL`;
  versi = yang `published`.

### 4. Approver & resolusi
- **Kunci keabsahan dievaluasi SAAT AKSI** (bukan saat submit): `user` = membership itu masih `active`;
  `role` = user aktif memegang role itu sekarang (fungsi publik baru `iam.services.members_with_role(role_id)`,
  bukan query tabel IAM dari modul approval); keduanya wajib punya akses company dokumen (scope ADR 0008 §6).
- `resolvers.py` = registry `approver_type → resolver`. Bagian A mendaftarkan `user` & `role`. **`position` &
  `supervisor` belum punya resolver → publish ditolak 422 `approval.approver_type_unavailable`** (kolom & CHECK
  sudah disiapkan). Modul HR kelak mendaftarkan resolvernya tanpa migrasi. Tidak ada fallback diam-diam
  (fallback otomatis ke role lain bisa memberi wewenang yang tak dimaksud).
- Penerima notifikasi `approval.requested` = hasil resolver level berjalan (maks `MAX_RECIPIENTS`).
- Payload notifikasi menyimpan kode jenis dokumen; teksnya memakai `ApprovalSpec.names` dalam bahasa penerima saat ditampilkan
  (#337). Jenis tanpa nama memakai kodenya.

**Review keamanan putaran 1 (diterapkan):** (a) `approval_status` milik engine — `TenantRepository.create/update`
menolak menulisnya (create hanya `draft`/NULL) dan listener `before_flush` menolak SEMUA perubahan/penyisipan status di
luar `engine_transition()` (422 `record.approval_status_protected`); dokumen `pending` menolak ubah kolom bisnis
walau di dalam engine; status tak termuat + ada perubahan = ditolak. (b) Akses approver dicocokkan dengan scope DOKUMEN
(`scope_all`, company penuh, atau cabang/gudang dokumen), juga untuk penerima `approval.requested`; `history()` memeriksa
izin lihat jenis datanya, lalu visibilitas dokumen, lebih dulu. (c) Baris versi dikunci `FOR UPDATE` saat ubah/publish; publish bersamaan → 409.
(d) `approval_requests`: `app_runtime` hanya UPDATE kolom keputusan (status, current_level, decided_at + kolom sistem);
FK komposit `(tenant_id, flow_version_id, route_id) → routes(tenant_id, version_id, id)`. (e) Komentar hanya saat `pending`;
publish menolak approver user/role tak aktif/terhapus.

### 5. Hook Record Framework
```python
class PurchaseOrder(BaseRecord, Base):
    __approval__ = ApprovalSpec(
        document_type="purchasing.purchase_order",
        context={"amount": "total_amount", "branch_id": "branch_id", "department_id": "department_id"},
        # opsional: status_column="approval_status", company_column="company_id"
    )
    approval_status: Mapped[str] = approval_status_column()  # draft|pending|approved|rejected|returned
```
- `ApprovalSpec` didaftarkan otomatis (`instrument_class`) ke registry; `document_type` duplikat → error impor.
  `custom.*` dibaca dari `custom_fields`. `category_ids` boleh dari metode `approval_context()` bila perlu join.
- `approval_status` didenormalisasi di dokumen agar framework bisa menjaga tanpa query modul approval.
- **Penjaga:** `TenantRepository.update` dan `.soft_delete` memanggil `ensure_not_approval_locked(record)` di
  `_get_for_write` → status `pending` = **409 `record.approval_pending`** (kelas `RecordApprovalPending` di
  `framework/errors.py`, pesan id+en). Alasan 409 (bukan 423/422): konflik dengan *state* sementara resource,
  selesai setelah keputusan; 423 adalah semantik WebDAV (lock token) dan 422 dipakai untuk kunci permanen
  (`record.posted_locked`). Lapis kedua: listener `before_flush` menolak UPDATE/soft delete pada model
  ber-`__approval__` yang nilai `approval_status` termuatnya `pending`, kecuali perubahan hanya
  `approval_status` (+ kolom sistem) di dalam konteks engine (`contextvar` `_engine_transition`).
- **Isi dokumen `approved` (#311):** mengubahnya harus memilih `reopen_on_change()` (perubahan pengguna, status kembali
  `draft` di flush yang sama) atau `keep_approval(record)` (langkah lanjutan kode modul, mis. posting; hanya dokumen itu). Tanpa pilihan, listener
  menolak dengan `UnguardedDocumentWrite` (galat program). Hapus dan pulihkan tidak mengubah isi, jadi tetap boleh.
  INSERT/UPDATE/DELETE ORM massal pada model ber-`__approval__` selalu ditolak, karena tidak melewati `before_flush`.
  Engine juga tidak boleh mengubah isi dan status dalam satu flush. Batasnya sama dengan ADR 0004: DML `text()` dan
  `connection().execute()` tidak terjaga, dan untuk persetujuan tidak ada lapis kedua seperti RLS.
- Transisi: `draft|returned → pending` (submit) → `approved` | `rejected` | `returned`. `rejected` final (tidak
  bisa diajukan ulang; buat dokumen baru/batal). `returned` = bisa diedit lalu submit ulang → **instance baru
  dengan versi terbit terbaru**. Auto-approve (`approved` + audit `status_change` `{approval: "not_required"}`)
  **hanya** bila tidak pernah ada versi terbit untuk `document_type` (flow tak ada / hanya draf). **Fail-closed:** bila
  pernah ada versi terbit tetapi tak ada jalur cocok, flow dinonaktifkan (`is_active=false`), atau tak ada versi terbit
  aktif → submit ditolak 422 `approval.no_route`. Publish mewajibkan **tepat satu** route default. Keputusan PO
  (Pertanyaan 1) menunggu; default ini fail-closed.

### 6. Engine (`ApprovalService`, tidak commit — transaksi milik pemanggil)
`submit(document_type, document_id)`, `approve(request_id, expected_level, comment=, idempotency_key=)`,
`reject(..., reason)` (wajib, strip ≥ 3 char → 422 `approval.reason_required`), `return_for_revision(...,
reason)` (wajib), `comment(request_id, text)` (siapa pun yang boleh melihat dokumen: submitter/approver level mana
pun; tidak mengubah status), `cancel(request_id)` (submitter; hanya saat `pending`; dokumen kembali `draft`), `history(document_type,
document_id)` (APV-05 riwayat).
- **Konkurensi:** urutan kunci tetap **dokumen → request**: `SELECT dokumen FOR UPDATE` (lewat registry, filter
  tenant ORM) lalu `SELECT approval_requests FOR UPDATE` (`populate_existing`). Dua approver bersamaan: yang
  kedua menunggu, lalu melihat `current_level`/`status` baru → 409 `approval.stale_level` (bila
  `expected_level` ≠ `current_level`) atau 409 `approval.not_pending`. Submit ganda: unik parsial instance
  `pending` → `IntegrityError` dipetakan ke "kembalikan instance yang ada".
- **Idempotensi:** `idempotency_key` (UUID dari klien) unik per tenant di `approval_actions`. Kunci sama + request
  & aksi sama → kembalikan hasil lama tanpa efek baru; kunci sama + payload beda → 409
  `approval.idempotency_mismatch`. Dicek setelah kunci request diambil (tanpa balapan).
- **Otorisasi aksi:** aktor harus approver sah level berjalan saat itu (§4) → selain itu 403
  `approval.not_approver` (tanpa membedakan "bukan approver" dan "request tak terlihat"; request tenant/company
  lain = 404). **Larangan self-approval:** pengaju, pembuat, dan semua yang mengubah isi dokumen sejak terakhir
  disetujui orang tidak boleh approve/reject/return → 403 `approval.self_approval`; user yang sudah approve satu level tidak
  boleh approve level lain di request yang sama (empat mata). Penyunting dicatat `before_flush` di kolom
  `approval_editors` (`approval_editors_column()`, wajib pada model ber-`__approval__`); hanya listener itu yang
  mengisinya, dan hanya persetujuan final oleh orang yang mengosongkannya; persetujuan otomatis tidak (Keputusan PO 30
  Des 2026, #310). Dokumen tidak boleh ditulis dengan SQL mentah, dan job yang bertindak untuk pengguna wajib mengisi
  pelakunya di konteks tenant: keduanya melewati catatan ini. Mengunggah lampiran dihitung sebagai mengubah isi (#325):
  saat berkas dikonfirmasi, pemilik tiket dan yang mengonfirmasi dicatat tanpa menaikkan `version`, jadi form yang
  terbuka tidak bentrok; karena itu catatan selalu ditambahkan ke isi baris saat ini (ekspresi SQL), tidak pernah ditulis
  ulang dari daftar yang termuat. Berkas yang menyusul setelah disetujui tidak menggugurkan persetujuan, tetapi pengunggahnya
  tetap tercatat untuk putaran berikutnya (tandanya di panel: #319). Mengubah baris dokumen sama dengan mengubah dokumennya
  (#341, ADR 0021 §10). Bila tidak ada approver sah tersisa, request tetap `pending` sampai dibatalkan
  submitter/admin (delegasi & eskalasi = APV-09, P2).
- **Audit:** setiap aksi → `record_event(session, action, entity_type=<document_type>, entity_id=document_id,
  company_id, details={request_id, level_no, approval_action, comment_len})` dengan `approve`/`reject` memakai aksi
  audit bawaan; `submit`/`return`/`cancel`/`comment` → `status_change` + `details.approval_action` (tanpa ubah
  CHECK `audit_log`). Perubahan `approval_status` dokumen terekam otomatis oleh recorder (ADR 0010).
- **Notifikasi:** jenis didaftarkan di `approval/events.py`: `approval.requested` (ke approver level berjalan),
  `approval.approved`, `approval.rejected`, `approval.returned` (ke submitter), `approval.commented` (ke
  submitter + approver yang sudah bertindak, kecuali aktor). Karena `notify()` WAJIB setelah commit (ADR 0017),
  aksi mengembalikan `ApprovalOutcome(request, notifications=[PendingNotification(...)])`; pemanggil memanggil
  `await service.dispatch(outcome)` setelah commit. `link` = path relatif dokumen dari `ApprovalSpec.link`.
  Payload tanpa nominal/isi dokumen (hanya nomor/jenis dokumen & nama aktor).

### 7. Permission (`approval/permissions.py`)
`core.approval.view` (riwayat & inbox), `core.approval.approve` (gerbang endpoint aksi; keabsahan per dokumen
tetap dari §4), `core.approval.configure` (kelola flow/versi). Submit memakai permission `edit` modul dokumen
(dicek controller modul pemilik). Manifest `approval`: `core=True`, `depends_on=("org", "iam", "audit",
"notifications")`, menu `approval.flows` → `/settings/approval-flows` (permission menu wajib `view` oleh validator manifest ADR 0012 → `core.approval.view`; halaman konfigurasi menegakkan `core.approval.configure` di endpoint, Bagian B).

## Pembagian implementasi

### Bagian A — PR issue #16 ini (±2 jam backend, tanpa HTTP)
File baru: `migrations/versions/20261218_0017_approval.py`; `app/framework/approval.py`;
`app/modules/approval/{__init__,models,conditions,resolvers,repositories,service,events,errors,permissions,
manifest}.py`. Diubah: `app/framework/repository.py` (panggil penjaga), `app/framework/errors.py`
(`RecordApprovalPending` + kode `approval.*` id+en), `app/modules/iam/services.py` (`members_with_role`),
`app/modules/registry.py` (manifest), `app/core/db` / impor model untuk autogenerate, `infra/sql/app_runtime.sql`
(cabut DELETE/TRUNCATE + UPDATE pada `approval_actions`), `tests/integration/models.py` (`ApprovalDoc` uji
ber-`__approval__`), `docs/adr/README.md`.

Test (PostgreSQL nyata, `app_rls_test`):
1. Unit `conditions.py`: tiap operator, Decimal string (tanpa float), field hilang = false, node/operator/field
   asing & kedalaman berlebih ditolak.
2. **AC bercabang:** flow PO dengan route `amount gt 50000000` → 2 level (role Manager, user Direktur) dan route
   default → 1 level; dokumen 50.000.000 → 1 level, 50.000.001 → 2 level; approve L1 lalu L2 → `approved`.
3. **AC versi:** submit → publish versi 2 (ubah level) → instance lama tetap memakai snapshot v1; submit baru
   memakai v2.
4. **AC kunci:** dokumen `pending` → `repository.update`/`soft_delete` = 409 `record.approval_pending`; ORM langsung
   ditolak listener; setelah `returned` bisa diedit lagi.
5. **AC audit & notifikasi:** tiap aksi menulis `audit_log` (aksi + `details.approval_action`); setelah commit +
   `dispatch` muncul baris `notifications` untuk penerima yang tepat.
6. Otorisasi: bukan approver 403, submitter/pembuat 403 `approval.self_approval`, user sama di dua level ditolak,
   member nonaktif ditolak; reject/return tanpa alasan 422.
7. Konkurensi: dua sesi approve level sama bersamaan → tepat satu sukses, lainnya 409; submit ganda → satu instance.
   Idempotensi: kunci sama diulang = tanpa aksi baru; kunci sama payload beda = 409.
8. Migrasi up/down, meta-test RLS & FK komposit lolos; `app_runtime` tidak bisa UPDATE/DELETE `approval_actions`.
9. Publish menolak `position`/`supervisor`, level berlubang, >1 route default; ubah versi terbit = 409.

### Bagian B — issue lanjutan
API `/api/v1/approval/...` (flows CRUD + publish, inbox "menunggu saya", aksi dengan `If-Match`/
`Idempotency-Key`, riwayat per record) + `IsolationSpec` & meta-test akses rute; tautan email aman sekali pakai
& re-login untuk nominal besar (APV-06); form konfigurasi web (APV-10 P1); resolver `position`/`supervisor`
dari modul HR; paralel (APV-08), delegasi/eskalasi/pengingat (APV-09).

## Konsekuensi
- **Rantai migrasi:** `0017` bertumpu pada head develop `0016` (PR #122 sudah merged). PR terbuka #82 (`0013`) juga
  bertumpu pada `0015` → siapa pun yang merge belakangan wajib menyambung ulang `down_revision` (rantai linear,
  tanpa merge-head) dan menjalankan ulang test migrasi.
- Dokumen yang butuh approval wajib punya kolom `approval_status` (migrasi modul pemiliknya).
- Snapshot JSON menggandakan definisi per instance (kecil: ≤ n level) demi jaminan APV-07.
- Approver role dievaluasi saat aksi: mencabut role langsung mencabut hak approve request berjalan.
- Notifikasi bergantung pada pemanggil memanggil `dispatch` setelah commit sampai outbox transaksional ada.

## Alternatif yang ditolak
- **Ekspresi bebas (Python/SQL/JSONLogic penuh)** untuk kondisi: risiko injeksi/DoS, sulit divalidasi tipe.
- **Seluruh definisi sebagai satu JSONB di versi:** tanpa FK komposit ke role/membership (referensi lintas
  tenant/terhapus tak tertangkap DB).
- **Hanya FK ke versi tanpa snapshot:** bergantung pada disiplin immutable; perbaikan data bisa mengubah alur
  berjalan.
- **Resolusi approver dibekukan saat submit (daftar user):** user yang keluar/dicabut role tetap bisa approve.
- **423 Locked** untuk dokumen menunggu: semantik WebDAV, tidak dipakai di kode error lain.

## Pertanyaan PO (default di atas berlaku sampai dijawab)
1. Tanpa flow/route yang cocok: (a) otomatis disetujui [rekomendasi, dengan audit], (b) diblokir sampai flow dibuat.
2. Self-approval: (a) dilarang total + empat mata antar level [rekomendasi], (b) boleh bila user satu-satunya
   approver (tenant kecil).
3. Jabatan/atasan sebelum HR ada: (a) tolak saat publish [rekomendasi], (b) fallback ke role cadangan per level.

## Addendum B1 — API HTTP
Prefix `/api/v1/approval` (`controllers.py`, `schemas.py`; semua perintah lewat `ApprovalService`, commit lalu
`dispatch(outcome)` lalu commit; kegagalan notifikasi dicatat di log dan tidak membatalkan keputusan).

| Endpoint | Permission |
|---|---|
| `GET /flows`, `GET /flows/{id}` (versi + route + level), `GET /document-types` | `core.approval.view` |
| `POST /flows`, `POST /flows/{id}/versions`, `POST /versions/{id}/routes`, `POST /routes/{id}/levels`, `PATCH`/`DELETE /routes/{id}` dan `/levels/{id}`, `POST /versions/{id}/publish` | `core.approval.configure` |
| `GET /inbox`, `GET /requests/{id}`, `GET /history?document_type&document_id`, `POST /requests/{id}/comment`, `POST /requests/{id}/cancel` | `core.approval.view` |
| `POST /requests/{id}/approve`, `/reject`, `/return` | `core.approval.approve` |
| `GET /requests` (semua yang menunggu) | `core.approval.configure` |

- **Submit tidak diekspos** sebagai endpoint generik: pengajuan dilakukan modul dokumen pemilik lewat
  `ApprovalService.submit` di dalam transaksinya sendiri (menjaga hak "ajukan" dan validasi dokumen di satu tempat).
  Sumber daya CRUD memakai `approval/submission.py`; perubahan setelah disetujui menggugurkan persetujuan (ADR 0021 §8).
- **Concurrency/idempotensi:** `expected_level` di body (pengganti `If-Match`; basi = 409 `approval.stale_level`),
  `Idempotency-Key` (UUID) opsional pada approve/reject/return; ulang kunci sama = 200 `replayed=true`.
- **Scope konfigurasi:** `FlowRepository`/`RequestRepository` memakai visibilitas company ala kurs (company NULL
  terlihat; company hanya bila dalam scope user dan sama dengan `X-Company-Id` aktif; tanpa scope = hanya tenant-wide).
  Semua mutasi (versi/route/level/publish) memeriksa flow induk: di luar scope = 404 seragam. Tulis alur tenant-wide
  wajib `scope.all`; alur company wajib company dalam scope; selain itu 403 `company.access_denied`. Pemilihan alur
  saat submit tidak bergantung pada scope pengaju. `GET /flows*` hanya menampilkan alur terlihat; id approver
  (`approver_membership_id`/`approver_role_id`) hanya dikembalikan bagi pemegang `configure` (selain itu null).
- **Ubah dan hapus isi draf (#277):** hanya pada versi draf (selain itu 409 `approval.version_immutable`), wajib `If-Match`, dan
  versinya dikunci dulu seperti `publish`. Menghapus route ikut menghapus jenjangnya. Menghapus jenjang memajukan jenjang sesudahnya,
  dan memberi jenjang nomor yang sudah dipakai menukar keduanya, jadi urutan 1..n tetap utuh. Prioritas route atau nomor jenjang baru yang
  sudah dipakai = 409 `approval.position_taken`. Approver diganti utuh (tipe beserta sumbernya). Alur tidak masuk Recycle Bin: isi yang
  dihapus tidak bisa dipulihkan ke versi yang sudah terbit. Setelah draf terbit, role lama bebas dihapus bila tak ada dokumen menunggu.
- **Nama, bukan kode (#327):** kedua halaman menampilkan jenis dokumen lewat kunci `model.<jenis>`; kode hanya cadangan. `GET /requests/{id}`
  memuat `document_label` dan `link`, dengan syarat baca yang sama. Alur kedua untuk jenis dan cakupan yang sama = 409 `approval.flow_exists`.
- **Pembatalan oleh pengelola alur (#16, Keputusan PO 29 Des 2026):** selain pengaju, pemegang `core.approval.configure` boleh membatalkan
  request `pending` yang dokumennya ada dalam scope-nya (di luar itu 404). Alasan wajib (≥ 3 karakter, masuk log aksi), pengaju diberi tahu
  (`approval.cancelled`), aksi tercatat di audit, dan dokumen kembali `draft`, tidak pernah `approved`. Bagi pengaju alasan opsional dan
  tanpa notifikasi. `GET /requests` menampilkan semua yang menunggu dalam scope (terlama dulu, batas pindai sama dengan inbox);
  `has_approver=false` menandai yang macet. `GET /requests/{id}` memuat `can_decide`, `can_comment`, dan `cancel_as` sebagai petunjuk UI.
- **Inbox:** request `pending` yang user boleh putuskan pada level berjalan, memakai aturan yang sama dengan aksi
  (resolver saat aksi, bukan pengaju/pembuat/penyunting, empat mata); dokumen dan log aksi dimuat sekali per kelompok
  (tanpa N+1); paginasi `page/page_size`. Status, company aktif, scope atas dokumennya, dan pengajuan aktor sendiri disaring di
  SQL. Penyetuju dihitung per request (hasilnya dipakai ulang dalam satu pembacaan), jadi pemeriksaan berhenti setelah 1000
  request terlama yang lolos saringan itu; bila masih ada sisanya, respons memuat `truncated` dan halamannya memberi tahu
  (#361). Tanda itu juga diterima pemegang `core.approval.view` yang bukan penyetuju; isinya hanya bahwa ada lebih dari 1000
  pengajuan dalam cakupannya sendiri. Resolver baru yang bergantung pada pengaju (mis. atasan) wajib memperluas kunci
  `_KnownApprovers`. Daftar pengelola (`/requests`) sepenuhnya disaring dan dipaginasi di SQL, tanpa batas itu. Perlu indeks/kolom hasil
  resolusi bila volume membesar.
  **Lintas perusahaan (#358, 30 Des 2026):** web tidak mengirim `X-Company-Id` ke `/inbox` dan `/requests/*`, jadi pengajuan dari semua
  perusahaan dalam scope user tampil dan bisa diputuskan; filter perusahaan di halaman itu mengirimnya. Karena pemanggil boleh tanpa
  company aktif, detail menilai modul aktif di perusahaan dokumennya, bukan di semua perusahaan. Tautan dokumen, juga di notifikasi,
  memuat `?company=`; web berpindah ke perusahaan itu bila ada di daftar perusahaan pengguna, lalu membuang parameternya (#361).
  Selama daftar itu dimuat, ID dari alamat sudah dikirim sebagai `X-Company-Id`, sama seperti pilihan tersimpan yang basi; server
  menolak perusahaan di luar akses.
- **Riwayat & detail request:** `core.approval.view`, dokumen induk ter-resolve lewat repository ber-scope (tenant,
  `X-Company-Id`, DataScope; selain itu 404 seragam), dan izin lihat jenis datanya dengan modul yang aktif (Keputusan PO
  30 Des 2026, #310). Izin itu diambil dari `__ui__` atau `ApprovalSpec.view_permission`; tanpa keduanya ditolak. Riwayat
  menjawab 403 sebelum dokumennya dimuat. Selama masih menunggu, detail juga terbuka bagi yang harus menanganinya:
  pengaju, penyetuju, dan pengelola alur; selain itu 404. Snapshot
  level di request tidak memuat id membership/role approver. Jenis dokumen tak terdaftar = 422.
- Error: 404 (tak ada/tenant lain/di luar scope), 403 (bukan approver, self-approval), 409 (stale/not pending/versi
  terbit/duplikat), 422 (alasan wajib, alur tak valid).
