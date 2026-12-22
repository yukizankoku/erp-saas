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
