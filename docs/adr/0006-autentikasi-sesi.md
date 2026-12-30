# 0006 — Autentikasi: password, token, sesi & perangkat

**Status:** Diusulkan (30 Nov 2026) — perubahan model keamanan = gerbang PO ·
**Rujukan:** issue #4 (P1-03), PRD §7.2 (CORE-IAM-02, CORE-IAM-06), §10.2, ADR 0004 §5, ADR 0005

## Konteks
Fase 1 butuh login sebelum API organisasi (#3 bagian B) dan permission (CORE-IAM-03/04). PRD §10.2 menetapkan Argon2id,
access token ≤ 15 menit, refresh token berotasi dengan deteksi pemakaian ulang, cookie `HttpOnly`/`Secure`/`SameSite`
untuk web, secure storage di mobile, lockout progresif, dan log keamanan append-only. Aplikasi berjalan di Vercel
serverless (banyak instance tanpa memori bersama) dengan Neon lewat PgBouncer mode transaksi.

## Keputusan
### 1. Tabel global (tanpa `tenant_id`/RLS) — migrasi `0003`
ADR 0004 §5 sudah menetapkan identitas user sebagai tabel global: satu email = satu akun lintas tenant; keanggotaan
tenant/role menyusul (CORE-IAM-01/03). Tabel: `users`, `auth_sessions`, `auth_refresh_tokens`, `auth_password_resets`,
`auth_throttles`, `security_events`. Hak `app_runtime`: SELECT/INSERT/UPDATE (tanpa DELETE); `auth_throttles` + DELETE;
`security_events` hanya SELECT/INSERT (append-only dari aplikasi). `infra/sql/app_runtime.sql` mencabut ulang hak
berlebih setiap kali dijalankan dan memverifikasinya. Setiap query sesi selalu menyertakan `user_id` pemilik (IDOR).

### 2. Password
- Argon2id lewat `argon2-cffi` (MIT), profil default RFC 9106 "low memory" (t=3, m=64 MiB, p=4); hash lama di-rehash
  saat login berhasil (tanpa cek kebijakan: password lama sudah terverifikasi). Hash/verify berjalan di executor Argon2
  milik sendiri (4 thread per proses, maks. 32 antre); penuh → 429 + `Retry-After: 1` (gagal cepat, memori terbatas).
- Slot Argon2 bersifat global per proses: banyak IP sekaligus dapat memenuhinya sementara (login semua user → 429
  singkat). Rate limit IP diterapkan sebelum slot dipesan sehingga satu IP tidak bisa melakukannya sendirian; risiko
  sisa diterima sampai ada WAF/rate limit di edge (fase VPS).
- Transaksi DB **tidak** pernah terbuka selama Argon2: login & konfirmasi reset = transaksi pendek (rate limit, klaim
  percobaan / cek token) → commit → Argon2 → transaksi kedua (hasil). Di transaksi kedua user dimuat ulang dengan
  `FOR UPDATE`: login hanya berhasil bila user masih aktif dan hash-nya sama dengan yang diverifikasi (user dinonaktifkan
  atau password direset selama Argon2 → 401, tanpa sesi); token reset dikunci & dicek ulang.
- Kebijakan berbasis panjang 12–128 karakter, tanpa aturan komposisi & tanpa rotasi paksa (ASVS 2.1). Cek password bocor
  (opsional di PRD) belum dibuat — butuh layanan pihak ketiga (gerbang PO).
- Field password memakai `SecretStr` tanpa batasan Pydantic; panjang dicek di service. Handler 422 global membuang
  `input`/`ctx` Pydantic (Problem Details `request.invalid`) sehingga body — termasuk field salah ketik — tidak pernah
  dipantulkan. Login dengan password > 1024 karakter langsung gagal tanpa hashing.

### 3. Token
- **Access token:** JWT HS256 (`PyJWT`, MIT), umur `AUTH_ACCESS_TOKEN_TTL_SECONDS` (default & maks. 900). Klaim wajib
  `sub`, `sid`, `typ=access`, `aud=erp-api`, `iat`, `exp`; algoritme dikunci HS256. Setiap request **juga** memeriksa
  sesi (`sid`) belum dicabut/kedaluwarsa dan user aktif → pencabutan & penonaktifan berlaku seketika (1 query PK).
  Rahasia `AUTH_TOKEN_SECRET` ≥ 32 karakter wajib di staging/production (`unsafe_reasons` → provider menolak);
  kosong di lokal/test = acak per proses. **Secret baru = gerbang PO.**
- **Refresh token:** 256 bit acak (`secrets.token_urlsafe(32)`), hanya SHA-256 yang disimpan. Satu login = satu sesi =
  satu keluarga token. Setiap refresh: baris token dikunci `FOR UPDATE`, ditandai `used_at`, token baru diterbitkan.
  Token yang sudah dirotasi dipakai lagi → sesi dicabut (`token_reuse`) sehingga seluruh keluarga, termasuk access token
  sesi itu, tidak berlaku. Umur idle 14 hari (diperpanjang per rotasi), umur absolut sesi 30 hari.
  Konsekuensi: dua refresh bersamaan dengan token yang sama (mis. dua tab) dianggap pencurian → klien web wajib
  menyerialkan refresh (satu promise bersama).
- **Web:** access token di body (disimpan di memori SPA, bukan `localStorage`); refresh token di cookie
  `refresh_token; HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth`. Refresh lewat cookie mewajibkan header
  `X-CSRF-Protection` (header kustom → lintas origin butuh preflight CORS). **Mobile:** `client=mobile` → refresh token
  di body untuk secure storage; tanpa cookie.
- **Sesi berganti di tab lain (#349):** cookie refresh dipakai bersama semua tab, jadi refresh di satu tab bisa menghasilkan
  sesi pengguna atau tenant lain. Klien API web karena itu dibuat per pengguna per tenant. Saat salah satunya berganti,
  juga saat keluar, klien lama ditutup: semua permintaannya ditolak `auth.session_changed`, termasuk pengulangan setelah 401
  dan langkah lanjutan yang masih berjalan (mis. konfirmasi unggahan). Kode yang menunggu jaringan tidak boleh mengambil klien
  baru untuk melanjutkan pekerjaan lama. Bila penggunanya berganti, semua state dibuang, halaman kembali ke beranda, dan
  pengguna diberi tahu.

### 4. Lockout & rate limit (tabel `auth_throttles`, kunci = SHA-256 namespace + nilai)
- Lockout per email (terdaftar atau tidak → bukan oracle keberadaan akun): percobaan ke-5 beruntun mengunci 30 dtk,
  lalu berlipat dua per percobaan hingga 15 menit; percobaan > 24 jam tidak dihitung beruntun; login berhasil/reset
  password mengosongkan penghitung. Selama terkunci password tidak diverifikasi → 429 `auth.too_many_attempts` +
  `Retry-After`. Percobaan dihitung **pesimis sebelum verifikasi** dalam satu upsert yang mengunci baris bucket dan
  memasang kunci di transaksi yang sama → permintaan paralel (dari IP mana pun) mendapat tepat satu verifikasi per
  siklus kunci (temuan tinggi review Security putaran 1).
  Konsekuensi: pihak lain dapat mengunci akun maksimal 15 menit per siklus (trade-off standar; MFA menyusul).
- Rate limit jendela tetap per IP: login 30/5 mnt, refresh 120/5 mnt, minta reset 10/15 mnt, konfirmasi reset
  20/15 mnt; minta reset per email 3/jam dan per kotak surat 5/hari (#393; alias `+` berbagi satu jatah sendiri), dan ke semua
  alamat yang belum terbukti 10/hari untuk seluruh server (#400), diam-diam (tetap 202). Konsekuensi: pihak lain bisa menghabiskan jatah reset sebuah alamat, dan pemiliknya harus menunggu
  hari berikutnya (UTC) kecuali tautan terakhirnya belum lewat 30 menit. Halaman Lupa kata sandi menyebutkannya.
- IP klien: alamat koneksi, kecuali `CLIENT_IP_HEADER` diisi header milik proxy tepercaya (daftar ber-koma → entri
  paling kanan, satu hop proxy). IPv6 dihitung per /64. **Vercel: set `CLIENT_IP_HEADER=x-real-ip`** (DevOps
  memverifikasi); staging/production tanpa nilai ini dianggap tidak aman (`unsafe_reasons` → endpoint auth menolak).
- Namespace bucket MFA (ADR 0007): `mfa-fail` = tebakan TOTP/pemulihan saja; `mfa-pw` = kegagalan password re-auth MFA
  (setup, activate, disable, regenerate). Sukses password tidak mereset `mfa-fail`.
- Port `Cache`/rate limiter (Redis, fase VPS) belum dibuat; logika ada di `AuthService` dan dapat dipindah ke port.

### 5. Respons tanpa oracle
Email tak terdaftar, password salah, akun tanpa password, dan akun nonaktif → 401 `auth.invalid_credentials` identik;
email tak dikenal tetap menjalankan satu verifikasi Argon2id tiruan. Permintaan reset password selalu 202 dengan isi
kosong; email dikirim di background task setelah respons.

### 6. Reset password
Token sekali pakai 256 bit (hash SHA-256), umur 30 menit; permintaan baru mematikan token lama (baris user dikunci →
satu token aktif). Tautan `<WEB_BASE_URL>/reset-password#token=…` (fragment: tidak terkirim ke server/log/Referer).
Konfirmasi: cek kebijakan, set hash baru, matikan semua token reset user, cabut **semua** sesi (`password_reset`),
kosongkan lockout, kirim email pemberitahuan "kata sandi diubah" (ASVS 2.2.3).
Email diantre di tabel global `email_outbox` dalam transaksi yang sama dengan aksinya (migrasi 0004, #59) dan dikirim
terpisah oleh endpoint internal ber-secret (`docs/runbooks/email.md`); `BackgroundTasks` tidak dipakai (di serverless dapat
menahan respons → oracle waktu, atau hilang). Outbox menyimpan nama template + parameter (token), bukan isi email; parameter
ditimpa `{}` setelah terkirim/gagal permanen/kedaluwarsa; penerima disamarkan setelah 30 hari. INSERT outbox menambah
selisih waktu < 1 ms pada permintaan reset akun terdaftar — diterima. Penyedia: Resend.

**Email terbukti (`users.email_verified_at`, #289, keputusan PO 29 Des 2026).** Akun bisa dibuat lewat tautan undangan
salinan (ADR 0008 §11) oleh orang yang bukan pemilik alamatnya. Kolom ini terisi saat akun **dibuat** dari undangan lewat
email, atau saat reset password berhasil. Akun lama yang bergabung lewat undangan email **tidak** menjadi terbukti:
pembuat akunnya bisa masih tahu password-nya, lalu memasang MFA yang tidak lagi lepas saat reset. Lebih ketat dari usulan awal #289.
- Reset pada akun yang emailnya **belum** terbukti ikut melepas MFA (termasuk setup yang belum aktif dan kode pemulihan),
  dicatat sebagai `mfa.disabled` (`reason: email_first_verified`) dan disebut di email pemberitahuan. Terjadi paling
  banyak sekali per akun; setelah itu reset tidak pernah menyentuh MFA.
- Konsekuensi yang diterima: pengguna sah yang bergabung lewat tautan salinan lalu memasang MFA kehilangan MFA-nya pada
  reset pertama. Sampai saat itu, akses ke kotak suratnya cukup untuk mengambil alih akunnya.
- Reset tidak mematikan undangan yang sudah diterbitkan akun itu (berlaku maks. 3 hari; bisa dicabut admin).
- Migrasi `0024` menandai akun lama sebagai terbukti, kecuali yang dibuat lewat tautan salinan. Jalankan sebelum kode
  baru dirilis: kode baru membaca kolom ini di setiap login.

### 7. Log keamanan (`security_events`)
`login.succeeded`, `login.failed`, `login.locked`, `login.blocked`, `logout`, `token.reuse_detected`,
`session.revoked`, `session.revoked_others`, `password_reset.requested`, `password_reset.completed` dengan `user_id`, `session_id`, IP,
user agent, `details` (email disamarkan `a***@domain`, tanpa password/token). Tanpa FK ke `users` (log hidup lebih lama
dari akun). Partisi bulanan & retensi menyusul bersama audit trail (CORE-AUD-04).

### 8. Endpoint (`/api/v1/auth`)
`POST /login`, `POST /refresh`, `POST /logout`, `GET /me`, `GET /sessions`, `DELETE /sessions/{id}`,
`POST /sessions/revoke-others`,
`POST /password-reset/request`, `POST /password-reset/confirm`. Dependency `get_current_principal` (deny-by-default)
dipakai endpoint lain; resolusi tenant/company dari keanggotaan menyusul (PRD §6.8: autentikasi → tenant → permission).

`POST /sessions/revoke-others` (#185) mencabut semua sesi user sendiri selain sesi pemanggil (alasan `revoked`) dan
menjawab `{"revoked": n}` (hanya sesi yang belum kedaluwarsa); satu event `session.revoked_others` berisi jumlah
(n = 0 → tanpa event). Urutan kunci user (`FOR NO KEY UPDATE`) → sesi (urut id); sesi pemanggil dicek ulang di bawah
kunci, sehingga dua panggilan bersamaan dari dua perangkat tidak saling mengeluarkan keduanya.

Batasan yang diterima (#189): tantangan MFA login (`mfa_challenges`, TTL 5 menit) yang sudah terbit **tidak** dibatalkan
oleh pencabutan sesi; tantangan itu tetap bisa diselesaikan, tetapi tetap butuh faktor kedua yang valid (pemegang
password + faktor kedua toh bisa login ulang). Membatalkannya lewat UPDATE di sini akan mengunci tantangan setelah user,
berlawanan dengan urutan kunci login MFA (tantangan → user). Setelah **ganti/reset password**, tantangan lama ditolak
saat verify (`created_at < users.password_changed_at`, dicek di bawah kunci user; ADR 0007). Sebaliknya, perubahan MFA (`setup`, `activate`, `disable`, `regenerate`) memverifikasi password di luar
transaksi lalu mengecek ulang sesi pemanggil di bawah kunci user (urutan user → sesi): sesi yang dicabut atau kedaluwarsa
selama verifikasi Argon2 dijawab 401 dan tidak mengubah MFA.

## Konsekuensi
- Endpoint bisnis berikutnya cukup memakai `CurrentPrincipal`; konteks tenant diset setelah keanggotaan tersedia.
- Butuh PO: `AUTH_TOKEN_SECRET` di Vercel (preview & production) dan `CLIENT_IP_HEADER=x-real-ip`; migrasi `0003` di Neon
  produksi lalu workflow `db-provision-roles` dijalankan ulang.
- Belum termasuk (issue lanjutan): MFA TOTP (wajib admin), peringatan login dari perangkat baru, undangan user,
  pemangkasan `auth_throttles` (sudah ada: `prune_auth_throttles`, job `auth.prune_throttles` berjalan sebagai
  `app_runtime` lewat pemicu dispatch outbox, #88; `purge_expired_auth_rows` role owner tetap tersedia) dan baris lama `email_outbox`, cek password bocor.

## Alternatif yang ditolak
- **Access token buram di database:** pencabutan seketika tanpa JWT, tetapi satu tulis per refresh plus satu tabel
  besar; JWT + cek sesi memberi pencabutan seketika dengan satu baca PK.
- **Refresh token di `localStorage`:** terbaca XSS. **Cookie `__Host-` ber-path `/`:** cookie ikut terkirim ke semua
  request; path `/api/v1/auth` membatasi paparan.
- **Rate limit di memori proses:** tidak berlaku lintas instance serverless.
- **User per tenant (email unik per tenant):** login butuh slug tenant dan bertentangan dengan ADR 0004 §5.
