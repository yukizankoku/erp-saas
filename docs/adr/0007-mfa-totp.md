# 0007 — MFA TOTP, kode pemulihan & enkripsi field

**Status:** Diusulkan (2 Des 2026) — perubahan model keamanan (auth, enkripsi, secret baru) = gerbang PO ·
**Rujukan:** issue #5 (P1-04), PRD CORE-IAM-02, ADR 0006 §1/§3/§4/§5/§7

## Konteks
ADR 0006 menunda MFA. PRD §10.2 mewajibkan faktor kedua untuk akun berhak istimewa (aturan role/tenant masuk di
P1-05). Kriteria: (1) user ber-MFA tidak menerima token sebelum kode TOTP/pemulihan valid; (2) kode pemulihan sekali
pakai & hanya disimpan sebagai hash; (3) user yang wajib-MFA tetapi belum mendaftar dipaksa mendaftar; (4) secret TOTP
terenkripsi di tingkat field.

## Keputusan
### 1. TOTP (`app/core/security/totp.py`)
RFC 6238 dengan stdlib: HMAC-SHA1, 6 digit, langkah 30 dtk, secret 160 bit (`secrets`, base32) — parameter yang
didukung semua aplikasi authenticator. Jendela ±1 langkah, `hmac.compare_digest`, semua langkah di jendela selalu
dihitung (tanpa early exit). Anti replay: `user_mfa.last_used_step`; kode dengan langkah ≤ nilai itu ditolak; pembaruan
terjadi di bawah kunci baris `user_mfa` (`FOR UPDATE`) sehingga dua permintaan paralel dengan kode sama hanya satu lolos.
Test vector RFC 6238 ada di `backend/tests/test_mfa_security.py`.

### 2. Enkripsi field (`app/core/security/field_crypto.py`)
AES-256-GCM (paket `cryptography`, Apache-2.0/BSD). Format blob: `0x01 | len(kid) | kid | nonce 12 B | ciphertext+tag`.
AAD mengikat nilai ke konteks: `user_mfa.totp_secret:<user_id>` (aktif) dan `user_mfa.totp_pending_secret:<user_id>`
(menunggu aktivasi) — blob tak bisa dipindah antar baris/kolom. Kunci dari env `FIELD_ENCRYPTION_KEYS` =
`kid1:base64key,kid0:base64key` (32 byte per kunci; **pertama = aktif**, sisanya hanya untuk dekripsi) → rotasi:
tambahkan kunci baru di depan, tulis ulang data (`needs_rotation`), lalu lepas kunci lama. Di staging/production kunci
hilang/rusak → `unsafe_reasons["field_crypto"]` + cipher yang gagal tertutup saat dipakai (login tanpa MFA tidak ikut
mati); di lokal/test tanpa env dipakai kunci dev publik yang bertanda `dev-insecure`. Nilai yang diisi tetapi rusak tidak
pernah jatuh ke kunci dev. Plaintext/kunci/ciphertext tak pernah masuk pesan error atau log. **Secret baru = gerbang PO.**

### 3. Skema — migrasi `0005` (tabel global, tanpa `tenant_id`/RLS, ADR 0006 §1)
`user_mfa` (secret aktif & pending terenkripsi, `enabled_at`, `last_used_step`), `mfa_recovery_codes` (`code_hash`,
`used_at`), `mfa_challenges` (hash token, `attempts`, `expires_at`, `used_at`, `client`, IP, UA); kolom
`users.mfa_required` (default false) dan `auth_sessions.mfa_verified`; nilai `mfa_changed` di CHECK `revoked_reason`.
Hak `app_runtime`: SELECT/INSERT/UPDATE saja (tanpa DELETE; kode pemulihan yang dipakai/dibatalkan hanya diberi
`used_at`). `infra/sql/app_runtime.sql` mencabut ulang & memverifikasinya. Baris `mfa_challenges` kedaluwarsa dipangkas
`purge_expired_auth_rows` (role owner).

### 4. Kode pemulihan
10 kode × 100 bit (`secrets`, base32, grup `XXXXX-XXXXX-XXXXX-XXXXX`), ditampilkan sekali. Disimpan sebagai
SHA-256(`mfa-recovery` ‖ user_id ‖ kode ternormalisasi): entropi tinggi sehingga hash cepat cukup (sama dengan refresh
token, ADR 0006 §3); user_id mencegah hash identik antar user. Konsumsi atomik `UPDATE … WHERE used_at IS NULL RETURNING`.
Aktivasi, regenerasi, dan disable membatalkan kode lama (`used_at`).

### 5. Alur login
Password benar + MFA aktif → `200 {"mfa_required": true, "mfa_token", "expires_in": 300}` tanpa sesi/token/cookie.
Token tantangan 256 bit acak (hash SHA-256 di `mfa_challenges`), TTL 5 menit, sekali pakai, maks. 5 kode salah lalu
mati; terikat ke user dan jenis klien (web/mobile menentukan cookie vs body). `POST /auth/mfa/verify {mfa_token, code |
recovery_code}` menerbitkan token normal; sesi bertanda `mfa_verified` dan access token membawa `amr: ["pwd","otp"]`
(refresh mempertahankan). Throttling: rate limit IP (30/5 mnt) + lockout progresif **per user** di `auth_throttles`
(bucket `mfa-fail`, aturan ADR 0006 §4) — penyerang yang memegang password tak bisa menebak kode lewat tantangan baru
berulang. Gagal pada tantangan (tak dikenal/kedaluwarsa/terpakai/habis jatah) → 401 `auth.mfa_invalid_challenge`;
kode salah → 401 `auth.mfa_invalid_code`. Tidak ada oracle keberadaan akun: tantangan hanya terbit setelah password valid.
`authenticate` juga menolak sesi tanpa `mfa_verified` bila MFA user aktif (menutup login yang berbarengan dengan aktivasi).

### 6. Pendaftaran & kelola (`/api/v1/auth/mfa/*`)
- `POST /totp/setup {password}` → secret base32 + URI `otpauth://` (QR dirender frontend; tanpa pustaka QR di backend). Disimpan
  pending+terenkripsi; mengulang setup menimpa pending. Satu-satunya tempat secret ditampilkan.
- `POST /totp/activate {password, code}` → MFA aktif, kode pemulihan (sekali), access token baru untuk sesi ini; sesi lain dicabut
  (`mfa_changed`); event `mfa.enabled`.
- `POST /totp/disable`, `POST /recovery-codes/regenerate`: re-auth = password **dan** kode TOTP/pemulihan; gagal salah
  satu → 403 `auth.mfa_reauth_failed` identik. Password diverifikasi di luar transaksi (ADR 0006 §2). Disable
  membatalkan kode, mencabut sesi lain, dan ditolak (`auth.mfa_required_by_policy`) bila `mfa_required_for(user)`.
- `GET /status` → `enabled`, `required`, `setup_pending`, `enabled_at`, `recovery_codes_remaining`.
- Event `security_events`: `login.mfa_challenge`, `mfa.failed`, `mfa.blocked`, `mfa.setup_started`, `mfa.enabled`,
  `mfa.activation_failed`, `mfa.disabled`, `mfa.recovery_codes_regenerated`, `mfa.recovery_code_used`,
  `mfa.reauth_failed`, `mfa.reauth_aborted` (sesi pemanggil dicabut/kedaluwarsa selama re-auth, #189). Tanpa
  secret/kode di `details`. Tantangan yang terbit sebelum `users.password_changed_at` ditolak saat verify
  (`auth.mfa_invalid_challenge`), sehingga tantangan dari password lama tidak bisa dipakai setelah reset (#189).

Namespace throttle: `mfa-fail` hanya untuk tebakan TOTP/pemulihan; `mfa-pw` untuk semua langkah password re-auth
(setup, activate, disable, regenerate), jadi satu bucket bersama.

Setup & activate **wajib password saat ini** (re-auth password dengan lockout progresif bucket `mfa-pw` sendiri — sukses password tidak mereset
`mfa-fail`, penghitung tebakan TOTP; tebakan kode di activate memakai `mfa-fail`, 1 jatah per panggilan;
gagal → 403 `auth.mfa_reauth_failed`, event `mfa.reauth_failed`) — token akses curian tanpa password tidak dapat
mendaftarkan authenticator penyerang (review Security putaran 1). Secret yang masih memakai kunci non-aktif
ditulis ulang dengan kunci aktif saat verifikasi TOTP berhasil. Kunci enkripsi tak tersedia → 503
`security.crypto_unavailable`.

### 7. Pendaftaran paksa
`mfa_required_for(user)` (kini hanya membaca `users.mfa_required`; **TODO P1-05:** wajib-MFA berbasis role admin dan
kebijakan seluruh tenant) true & MFA belum aktif → login tetap menerbitkan token, access token membawa `mfa_setup: true`;
dependency `CurrentPrincipal` menolak semua endpoint dengan 403 `auth.mfa_setup_required`, kecuali yang memakai
`SetupPrincipal`: setup, activate, status, `me`, logout. Status wajib-daftar diturunkan dari DB di setiap request (`mfa_required_for(user)` dan MFA belum aktif), bukan dari
klaim JWT: `mfa_required` yang baru dinyalakan berlaku seketika; klaim `mfa_setup` hanya informasi untuk klien.
Endpoint bisnis berikutnya otomatis terlindungi karena memakai `CurrentPrincipal`.

## Konsekuensi
- Butuh PO: env `FIELD_ENCRYPTION_KEYS` (secret baru: 32 byte acak base64 per kunci, mis.
  `python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"`) di Vercel staging/production sebelum
  rilis; migrasi `0005` di Neon lalu workflow `db-provision-roles`; dependensi baru `cryptography`.
- Kehilangan semua kunci = user ber-MFA terkunci dari TOTP (kode pemulihan juga butuh MFA aktif → reset manual oleh admin
  platform); simpan kunci di secret manager dengan cadangan.
- Reset password tidak melepas MFA, kecuali sekali pada akun yang emailnya belum terbukti (ADR 0006 §6, #289).
- Lockout per user dapat dipicu pihak yang tahu password (maks. 15 menit) — trade-off yang sama dengan ADR 0006 §4.
- Kunci dev publik hanya dipakai di `local`/`test`; `preview`/`staging`/`production` tanpa kunci valid gagal tertutup.
- Downgrade migrasi `0005` **menolak** (RuntimeError) bila ada user dengan MFA aktif: akan membuang secret dan diam-diam
  menghapus faktor kedua; nonaktifkan MFA mereka dulu.
- Belum termasuk: WebAuthn/passkey, SMS/email OTP, "ingat perangkat ini", UI (issue frontend terpisah).

## Alternatif yang ditolak
- **Pustaka `pyotp`:** RFC 6238 hanya ~40 baris stdlib; satu dependensi lebih sedikit, perilaku (replay, window) kita kendalikan.
- **Secret TOTP dihash:** TOTP butuh secret mentah untuk menghitung kode — harus bisa didekripsi, jadi enkripsi field.
- **Kunci enkripsi dari `AUTH_TOKEN_SECRET`:** mengikat rotasi dua hal berbeda; kunci khusus + `kid` memungkinkan rotasi sendiri.
- **Fernet:** tak ada AAD; AES-GCM memberi pengikatan konteks dan format yang kita versikan sendiri.
- **Kode pemulihan di-hash Argon2:** entropi 100 bit membuat stretching tak berguna dan menambah beban slot Argon2.
- **Tantangan sebagai JWT tanpa state:** tak bisa sekali-pakai/dibatasi percobaannya; tabel `mfa_challenges` murah.
- **Menerbitkan token terbatas (scope `mfa_pending`) setelah password:** melanggar kriteria 1 (tak boleh ada token).
