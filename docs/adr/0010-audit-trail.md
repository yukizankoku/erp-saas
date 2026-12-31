# 0010 — Audit trail (bagian A: skema, perekam otomatis, baca di service)

**Status:** Diusulkan (5 Des 2026) · **Rujukan:** issue #9, PRD §7.4 CORE-AUD-01/02/04, ADR 0004, ADR 0008
(migrasi `0009` perlu re-chain setelah PR yang menambah `0008` merge)

## Konteks
Setiap perubahan record bisnis harus tercatat siapa/kapan/apa (lama → baru), tahan-ubah dari sisi aplikasi, terisolasi
per tenant, tidak membocorkan rahasia, dan tetap murah saat tabel membesar. Bagian B (menunggu PR #74): HTTP API
tenant-scoped, viewer global, retensi per paket, CORE-AUD-05/06.

## Keputusan
1. **Tabel `audit_log`** (`app/framework/audit/models.py`, bukan `BaseRecord`): `id` UUIDv7, `tenant_id`, `occurred_at`,
   `actor_user_id`, `action` (CHECK allowlist: create, update, delete, restore, status_change, approve, reject, print,
   export, import, login, logout, login_failed), `entity_type` (nama tabel), `entity_id`, `company_id`, `changes` JSONB,
   `details` JSONB (metadata non-diff), `source` (ui/api/sync/import/system), `ip`, `user_agent` (≤ 512), `request_id`.
   Tanpa FK ke `tenants` (log hidup lebih lama) dan tanpa `UNIQUE (tenant_id, id)`: tak ada yang merujuknya, dan unique
   pada tabel berpartisi wajib memuat kunci partisi → dikecualikan eksplisit di meta-test FK (`fk_meta`, `test_rls_meta`).
2. **Partisi bulanan** `RANGE (occurred_at)` (UTC), PK `(id, occurred_at)`. Migrasi membuat 2026-12 s.d. 2028-12 + partisi
   `DEFAULT` (jaring pengaman; partisi baru gagal dibuat bila baris yang berlaku sudah ada di DEFAULT → buat partisi
   *sebelum* bulannya). Indeks di induk (`tenant_id` + `occurred_at` / entitas / aktor) otomatis turun ke partisi.
   Helper SQL `audit_log_create_partition(date)` (idempoten; dijalankan owner, EXECUTE dicabut dari PUBLIC) — lihat
   `docs/runbooks/audit-partitions.md`. Rentang tanggal pada kueri memangkas partisi.
3. **RLS di induk dan di setiap partisi** (ENABLE + FORCE + policy `tenant_isolation` yang sama, ADR 0004 §5; meta-test
   memeriksa semua `relkind r/p` ber-`tenant_id`). Selain itu `app_runtime` **tidak diberi hak apa pun pada partisi**
   (akses lewat induk tidak memeriksa hak partisi): tak ada jalur memutar lewat nama partisi, dan seandainya hak keliru
   diberikan, policy partisi tetap mengisolasi tenant. `audit_log_secure_partition` menerapkan keduanya pada setiap
   partisi baru; `infra/sql/app_runtime.sql` mencabut ulang & memverifikasi (idempoten, juga setelah `GRANT ON ALL TABLES`).
4. **Append-only:** `app_runtime` hanya `SELECT, INSERT` pada induk — tanpa UPDATE/DELETE/TRUNCATE; tak ada endpoint ubah/hapus.
   Pemangkasan retensi = pekerjaan role owner (`DROP`/`DETACH` partisi), bukan aplikasi.
5. **Perekam otomatis** (`framework/audit/recorder.py`): listener `after_flush` pada `Session` (diimpor `repository.py`)
   menulis baris lewat koneksi sesi yang sama → atomik dengan datanya (commit/rollback/savepoint ikut). Hanya
   `BaseRecord`; model dapat `__audit_disabled__`, `__audit_exclude__` (kolom dibuang), `__audit_redact__`.
   INSERT → `create` (snapshot kolom non-noise terisi); UPDATE → `update` (hanya kolom berubah `{old,new}`; `old`
   dihilangkan bila atribut tak dimuat), `status_change` bila `status` berubah, `delete`/`restore` bila `deleted_at`
   berubah; DELETE fisik → `delete` (snapshot). UPDATE tanpa perubahan nyata tidak menulis baris. Kolom noise
   (`updated_*`, `version`, `created_*`, id/tenant) tidak masuk diff. `tenant_id` baris = tenant entitas; RLS
   `WITH CHECK` menolak bila ≠ konteks transaksi. Tulis tanpa konteks tenant tetap gagal tertutup (RLS).
6. **Redaksi** (`redaction.py`): nama kolom/kunci JSON bersarang yang cocok `password|secret|token|totp|otp|recovery|
   api_key|private_key|credential|cvv|ciphertext|*_hash|*_enc|*_encrypted|pin` diganti `"[redacted]"` (perubahan tercatat,
   nilai tidak); nilai `bytes` (kolom `field_crypto`) selalu diredaksi; string dipotong 2000 karakter; UUID/Decimal/
   tanggal/enum diserialisasi aman. `redact_error` (antrean job) dibiarkan: khusus teks error bebas, bukan field terstruktur.
   **Aturan PII:** kolom `str` yang memuat PII/rahasia yang namanya tak tertangkap denylist (kunci storage, NPWP, alamat
   pribadi, dsb.) WAJIB dideklarasikan di `__audit_redact__` model-nya (kini: `Attachment.storage_key`,
   `Company.logo_key`/`npwp`); review PR model baru memeriksanya.
   Data pribadi yang tetap boleh diekspor pengguna berizin (email, telepon, alamat, catatan kontak) memakai
   `__audit_personal__`: di audit sama-sama diredaksi, bedanya kolom `__audit_redact__` juga tidak bisa diekspor atau
   difilter. Modul hasil generate menulis `personal: true` di field spesifikasinya. Nama dan kode record tetap tercatat.
   Field kustom: per key, menurut tanda `personal` di definisinya atau nama yang cocok denylist (ADR 0014 §14).
7. **`AuditContext`** (contextvar beku; `context.py`) diisi `AuditContextMiddleware` (ASGI murni): IP dari fungsi
   `client_ip` milik auth (`CLIENT_IP_HEADER`, tanpa model kepercayaan baru), user-agent, `X-Request-ID` (divalidasi,
   atau dibuat server), `source="api"`. Di luar request: `source="system"`. Aktor = `AuditContext.actor_user_id` atau
   `TenantContext.user_id`. `audit_context(source="import"|"sync"...)` untuk job/impor.
   **Batas kepercayaan:** `X-Request-ID` datang dari klien = tak tepercaya (hanya label korelasi, divalidasi pola &
   panjang; jangan dipakai untuk keputusan keamanan). Parameter override `record_event` (`actor_user_id`, `source`,
   `company_id`, `entity_*`) TIDAK BOLEH berasal dari input request. IP dibersihkan (`%scope` dibuang, ≤ 45 karakter).
   Perekam otomatis hanya melihat flush ORM: bulk Core/`update()`/`delete()` tidak terekam, pemanggilnya WAJIB memanggil
   `record_event` eksplisit. Objek bermasalah (`UnmappedInstanceError`) dilewati + dilog, bukan membuang seluruh batch.
8. **Event auth:** identitas (`users`) global dan token belum membawa tenant saat login → `login`/`login_failed` tetap hanya di
   `security_events` (global, sudah ada; tidak diduplikasi). `record_auth_event` menulis ke `audit_log` **hanya bila tenant
   diketahui**; kini dipakai `logout` (klaim `tid` token), ditulis SETELAH pencabutan sesi di-commit dan kegagalannya hanya dilog — audit tak pernah membatalkan revoke. `login`/`login_failed` per tenant dihubungkan di bagian B
   saat ada pemilihan tenant; tidak ada pelemahan RLS (tidak ada baris tanpa tenant).
9. **Baca & event umum:** `AuditService.history(entity_type, entity_id)`, `.search(AuditFilters, limit ≤ 200, cursor)`
   (keyset `(occurred_at, id)` menurun, selalu `tenant_id` konteks + RLS), `record_event(action, ...)` untuk
   print/export/import/approve/reject. Permission `core.audit.view` terdaftar (pemeriksaan di HTTP bagian B).

## Konsekuensi
- Satu INSERT per flush yang berubah (executemany) di transaksi yang sama: biaya kecil, tanpa job asinkron/kehilangan event.
- Bila partisi bulan berikutnya terlupa, baris masuk DEFAULT (tidak hilang); runbook & job pemeliharaan menutup ini.
- Diff `update` dari atribut yang di-set tanpa dimuat tidak punya `old` (repository selalu memuat dulu).
- Ditunda ke bagian B: HTTP API tenant-scoped (butuh PR #74), viewer global, retensi/pangkas per paket, CORE-AUD-05/06,
  login/login_failed per tenant, job otomatis pembuat partisi.

## Alternatif
- Trigger DB: tak tahu aktor/IP/request; sulit redaksi → ditolak. `before_flush`: id UUIDv7 belum terisi → ditolak.
- Tabel audit per modul/per tenant: menduplikasi pola & migrasi → ditolak. Hak partisi + policy saja: hak keliru cukup
  untuk lintas-partisi → dipilih tanpa hak + policy sebagai lapis kedua.

## Addendum bagian B: HTTP API (issue #9)
- **Endpoint** (read-only, tanpa POST/PUT/PATCH/DELETE; audit append-only), keduanya `require_permission("core.audit.view")`:
  `GET /api/v1/audit/records/{entity_type}/{entity_id}` (riwayat satu record) dan `GET /api/v1/audit/events` (penampil global;
  filter `actor_user_id`, `action` berulang, `entity_type`, `entity_id`, `company_id`, `date_from` inklusif, `date_to` eksklusif,
  `limit` 1..200 default 50, `cursor`). Respons `{items, next_cursor}`; item tanpa `tenant_id`/`details`/`request_id`, `changes`
  sudah diredaksi saat penulisan. `action` di luar `ACTIONS`, kursor rusak (`InvalidCursor`), dan `date_from >= date_to` → 422
  `request.invalid`.
- **Scope company (fail-closed, di `AuditService`, bukan controller):** `visible_company_ids(scope, X-Company-Id)`. Scope `all` →
  seluruh tenant (termasuk event tanpa `company_id`, mis. auth/logout); selain itu hanya `full_companies` (audit tak punya
  dimensi cabang/gudang, jadi scope cabang/gudang tidak melihat apa pun). `X-Company-Id` mempersempit ke company itu saja
  (event tanpa company tidak ikut). Filter `company_id` klien hanya berpotongan dengan batas ini, tidak pernah memperluas.
  Event tanpa company hanya terlihat bagi scope penuh tenant tanpa company aktif.
  Perubahan pada company itu sendiri dicatat dengan `company_id` = `id`-nya (`company_of`, #287), jadi pemegang company X
  melihat riwayat company X dan bukan company lain. Entri dari sebelum #287 tidak diisi ulang (log append-only).
  Karena itu nilai field kustom company yang dibatasi role juga terbaca di audit oleh pemegang company itu (ADR 0014 §7).
  Web tidak mengirim `X-Company-Id` ke `/audit/*` (#357, 30 Des 2026): Log Audit menampilkan semua yang boleh dilihat, dan
  perusahaan dipilih lewat filter `company_id`. Sebelumnya perubahan role dan anggota tidak pernah tampil di layar itu.
- **Izin:** `core.audit.view` otomatis dimiliki Owner (`grants_all`) dan template Admin (`*.*.*`); template lain tidak (tanpa
  migrasi data; role yang sudah ada di tenant lama mengikuti pola template, tidak diubah).
- **Catatan keamanan (review #9B):** `core.audit.view` adalah izin baca **lintas modul**: pemegangnya melihat `changes` entitas
  modul mana pun serta IP/user agent user lain, jadi hanya untuk peran admin. Tindak lanjut: saring `entity_type` menurut izin
  view modul terkait. Query tanpa rentang tanggal dapat memindai semua partisi; tindak lanjut: rentang default/maksimum.
  Validasi input: tanggal dibatasi tahun 1970-9000 (juga di kursor), `entity_type` ≤ 64 karakter `[A-Za-z0-9_.]`, `action`
  berulang ≤ jumlah `ACTIONS` (di-dedupe); pelanggaran → 422.

## Addendum C — login per tenant (#9 B, 22 Des 2026)
- Sejak tenant dikunci di token (ADR 0008 §4), masuk tenant terjadi di titik yang jelas: login dengan `tenant_id`,
  `POST /auth/mfa/verify` dengan tenant dari challenge, dan `POST /auth/switch-tenant`. Setelah cek keanggotaan lolos,
  ketiganya menulis `audit_log` tenant tujuan: `action=login`, `entity_type=users`, `entity_id`=user, `details={"via":
  "login"|"switch"}`, IP & user agent dari request.
- Ditulis di **transaksi yang sama** dengan sesi/`active_tenant_id`: gagal mencatat → login/switch gagal (5xx), tidak
  ada token ber-`tid` tanpa jejak audit (berbeda dengan `logout`, yang sengaja best-effort setelah revoke).
- Tenant asal (`from_tenant_id`) hanya di `security_events` global — tidak ditulis ke audit tenant tujuan.
- `login_failed` tetap hanya di `security_events`: kegagalan kredensial terjadi sebelum keanggotaan terbukti, dan
  mencatatnya ke tenant yang diminta akan menjadi oracle/penulisan oleh pihak tak dikenal. Penolakan keanggotaan (403)
  juga tidak menulis audit tenant.
- Audit `logout` yang gagal ditulis → satu record log `event=audit.write_failed`, `audit_action=logout` (metrik/alert, #154).
- `audit_log.request_id` = `X-Request-ID` klien bila lolos format `^[A-Za-z0-9._-]{1,64}$`: hanya untuk korelasi, **tidak
  tepercaya** (klien dapat memilih/menabrakkan nilainya); jangan dipakai untuk keputusan keamanan.
