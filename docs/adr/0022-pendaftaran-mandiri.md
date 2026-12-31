# ADR 0022 — Pendaftaran mandiri

**Status:** Diterima (keputusan PO 30 Des 2026) · **Kebutuhan:** CORE-ORG-01, PRD §12 · **Issue:** #26

## Konteks
Tenant selama ini hanya dibuat lewat seed atau tim platform: role database aplikasi (`app_runtime`) hanya boleh membaca
`tenants` (ADR 0008 §8). Pendaftaran mandiri membutuhkan aplikasi yang bisa membuat tenant, tanpa memberinya hak mengubah
tenant lain, dan tanpa memberi tahu siapa saja yang sudah menjadi pelanggan.

## Keputusan
1. **Tertutup secara bawaan.** `SIGNUP_ENABLED` (bawaan `false`) hanya dinyalakan atas perintah PO. Selama tertutup semua
   rutenya menjawab 403 `iam.signup_closed`, termasuk tautan yang sudah terkirim. `GET /iam/signup` memberi tahu statusnya.
2. **Alur** (`iam/signup.py`): email → selalu 202 yang sama → tautan sekali pakai 24 jam di email → nama, kata sandi, nama
   perusahaan, dan industri → akun, tenant, 10 role bawaan, dan Trial 30 hari dalam satu transaksi. Sebelum itu tidak ada
   akun atau tenant. Tidak ada sesi yang dibuat; pendaftar lalu masuk seperti biasa.
3. **Satu email, satu tenant.** Email yang sudah punya akun terbukti menerima ajakan masuk, bukan tautan (akun yang belum
   terbukti: lihat Konsekuensi). Karena akun tidak pernah dihapus, Trial tidak bisa diulang dengan email yang sama. Tenant
   tambahan dibuat tim platform.
4. **Tenant lewat satu fungsi database.** `platform_create_tenant(name, slug)` (`SECURITY DEFINER`, `search_path` terkunci,
   EXECUTE hanya untuk `app_runtime`) memeriksa isinya, membuat UUIDv7 sendiri, dan hanya bisa menambah baris aktif. Hak
   `app_runtime` di `tenants` tetap SELECT. `iam.provisioning.provision_tenant` adalah satu-satunya pemanggilnya.
5. **`auth_signups`** (global, tanpa RLS): hash token, bukan tokennya; satu tautan aktif per email (yang baru mematikan yang
   lama). Email yang tidak menyelesaikan pendaftaran dihapus sehari setelah tautannya kedaluwarsa; yang selesai disamarkan,
   karena alamat utuhnya sudah ada di akunnya. Penerima di `email_outbox` disamarkan setelah 30 hari, seperti email lain.
   Barisnya mencatat tenant yang dibuat dan pilihan industri, untuk template industri nanti.
6. **Slug** dibuat dari nama perusahaan dan selalu berakhiran acak. Slug polos akan membocorkan nama yang sudah terpakai.
7. **Batas laju:** 10 permintaan per jam per IP, 40 email per hari untuk seluruh server (`SIGNUP_EMAILS_PER_DAY`, sesuaikan
   dengan kuota penyedia email), 3 per jam dan 5 per hari per alamat, sama untuk semua alias `+` di satu kotak surat
   (diam-diam), dan 5 tenant per hari per IP. Email yang bisa dipicu tanpa akun dikirim setelah semua email
   lain (`register_template(yields=True)`), supaya banjir permintaan tidak menahan email reset kata sandi.

## Konsekuensi
- Email pendaftaran tidak memuat isian pengunjung, karena alamatnya belum terbukti miliknya.
- **Undangan setelah pendaftaran dibuka (#384, keputusan PO 30 Des 2026):** siapa saja bisa menjadi admin tenant, jadi:
  1. **Akun yang emailnya belum terbukti bisa diambil alih** lewat tautan pendaftaran, sama seperti lewat reset kata sandi
     (`restart_account`): kata sandi diganti; sesi, token reset, dan MFA lama mati; pemiliknya diberi tahu lewat email.
     Foto profil lama dihapus. Halaman menyebutkannya lebih dulu. Keanggotaannya di tenant lain tetap, karena bisa jadi
     itu memang tempat ia bekerja. Akun yang sudah terbukti atau dinonaktifkan tidak pernah diambil alih.
  2. **Tautan undangan yang disalin tidak menyebut apakah emailnya punya akun** (`has_account: null`); halaman menawarkan
     membuat akun dan masuk. Token yang dikirim lewat email tetap menyebutnya.
  3. **Tenant Trial: 20 undangan per hari**, dihitung untuk email, kirim ulang, dan undangan yang tautannya disalin.
- **Sisa risiko undangan:** mendaftar lewat tautan salinan untuk email yang sudah punya akun tetap ditolak 409, jadi admin
  masih bisa menebak dengan mencoba mendaftarkan. Biayanya satu undangan per email dan, bila emailnya bebas, sebuah akun
  yang bisa diambil alih pemiliknya; kegagalan lain dijawab sama untuk keduanya. Pemilik email yang mengambil
  alih akun masih melihat tenant asing di daftar tenantnya. Anggota tidak bisa keluar sendiri (keputusan PO 31 Des 2026,
  #395); hanya admin tenant itu yang bisa menonaktifkannya.
- **Email undangan semua tenant Trial dibatasi bersama-sama** (#389): 20 per hari (`TRIAL_INVITE_EMAILS_PER_DAY`), karena satu
  orang bisa membuat beberapa tenant. Bila habis, undangan tetap bisa dikirim lewat tautan; paket berbayar tidak terhalang.
  Email undangan juga keluar setelah email lain, seperti email pendaftaran. Sisa risiko: dua tenant Trial cukup untuk
  menghabiskan jatah hari itu bagi tenant Trial lain, yang lalu hanya bisa mengundang lewat tautan.
- **Email reset kata sandi maksimal 5 per hari per kotak surat** (#393), supaya satu akun tidak menghabiskan kuota email.
  **Ke alamat yang belum terbukti maksimal 10 per hari untuk seluruh server** (#400, `UNPROVEN_RESET_EMAILS_PER_DAY`), karena
  satu tenant bisa membuat banyak akun beralamat karangan lewat tautan undangan. Sisa risiko: bila jatah itu dihabiskan
  orang lain, pemilik akun yang belum terbukti menunggu sampai besok atau memakai tautan pendaftaran. Jatah itu juga bisa
  dipakai menebak apakah sebuah email punya akun yang belum terbukti; setara dengan tebakan lewat undangan di atas. Banyak
  akun terbukti bersama-sama masih bisa menghabiskan kuota (#402).
- **Email notifikasi tenant Trial juga dibatasi** per tenant dan bersama-sama (#397, ADR 0017 §6).
- **Kuota penyedia 100 email per hari** dibagi: pendaftaran 40, undangan Trial 20, notifikasi Trial 10, dan reset ke alamat
  yang belum terbukti 10 (menjadi 20 bila semuanya diselesaikan, karena pemberitahuannya ikut dikirim). Sisanya untuk reset
  kata sandi lain dan tenant berbayar, karena urutan kirim (`yields`) tidak menyisihkan kuota.
- **Sebelum dibuka:** putuskan #402, dan `CLIENT_IP_HEADER` wajib benar di produksi; tanpa itu semua pengunjung berbagi satu
  batas laju.
- **Sisa risiko:** batas seluruh server bisa dihabiskan dengan banyak alamat dan IP, sehingga pendaftaran berhenti sampai
  hari berikutnya; email lain tetap jalan. Alamat berbeda milik orang yang sama (mis. `nama+1@gmail.com`) tetap bisa mendapat
  Trial baru. Tidak ada captcha; ditinjau lagi sebelum pendaftaran dibuka.
- Halaman web: `/signup`; setelah mendaftar, pengguna mendarat di halaman Perusahaan untuk membuat perusahaan pertamanya.
  Halaman itu menampilkan panduan selama tenant belum punya perusahaan; setelah perusahaan pertama dibuat, pengguna dibawa ke
  Beranda yang memuat "Langkah awal" (perusahaan, cabang, anggota, modul; hanya langkah yang ada di menu pengguna) (#26).
  Belum ada: template industri dan data contoh (menunggu modul Akuntansi dan master data Fase 2).

## Alternatif
- Memberi `app_runtime` hak INSERT di `tenants`: status dan kolom baru nanti ikut terbuka untuk ditulis aplikasi.
- Membuat akun dulu lalu memverifikasi email: orang lain bisa menduduki alamat yang bukan miliknya (#289).
