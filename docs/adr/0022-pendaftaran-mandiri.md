# ADR 0022 — Pendaftaran mandiri (bagian A: backend)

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
3. **Satu email, satu tenant.** Email yang sudah punya akun menerima ajakan masuk, bukan tautan. Karena akun tidak pernah
   dihapus, Trial tidak bisa diulang dengan email yang sama. Tenant tambahan dibuat tim platform.
4. **Tenant lewat satu fungsi database.** `platform_create_tenant(name, slug)` (`SECURITY DEFINER`, `search_path` terkunci,
   EXECUTE hanya untuk `app_runtime`) memeriksa isinya, membuat UUIDv7 sendiri, dan hanya bisa menambah baris aktif. Hak
   `app_runtime` di `tenants` tetap SELECT. `iam.provisioning.provision_tenant` adalah satu-satunya pemanggilnya.
5. **`auth_signups`** (global, tanpa RLS): hash token, bukan tokennya; satu tautan aktif per email (yang baru mematikan yang
   lama). Email yang tidak menyelesaikan pendaftaran dihapus sehari setelah tautannya kedaluwarsa; yang selesai disamarkan,
   karena alamat utuhnya sudah ada di akunnya. Penerima di `email_outbox` disamarkan setelah 30 hari, seperti email lain.
   Barisnya mencatat tenant yang dibuat dan pilihan industri, untuk template industri nanti.
6. **Slug** dibuat dari nama perusahaan dan selalu berakhiran acak. Slug polos akan membocorkan nama yang sudah terpakai.
7. **Batas laju:** 10 permintaan per jam per IP, 100 per jam untuk seluruh server, 3 per jam dan 5 per hari per kotak surat
   (`a+1@x` = `a@x`, diam-diam), dan 5 tenant per hari per IP. Email yang bisa dipicu tanpa akun dikirim setelah semua email
   lain (`register_template(yields=True)`), supaya banjir permintaan tidak menahan email reset kata sandi.

## Konsekuensi
- Email pendaftaran tidak memuat isian pengunjung, karena alamatnya belum terbukti miliknya.
- **Sebelum dibuka** (menunggu keputusan PO, #384): undangan dirancang saat admin tenant masih pelanggan yang dikenal. Setelah
  pendaftaran dibuka, siapa saja bisa menjadi admin dan (a) menduduki email orang lain lewat tautan undangan yang disalin,
  (b) menebak email yang sudah punya akun, dan (c) mengirim banyak undangan. `CLIENT_IP_HEADER` juga wajib benar di produksi.
- **Sisa risiko:** alamat berbeda milik orang yang sama (mis. `nama+1@gmail.com`) tetap bisa mendapat Trial baru. Tidak ada
  captcha; ditinjau lagi sebelum pendaftaran dibuka.
- Belum ada: halaman web, perusahaan pertama (sementara dibuat di halaman Perusahaan setelah masuk), template industri, dan
  data contoh. Dua yang terakhir menunggu modul Akuntansi dan master data Fase 2.

## Alternatif
- Memberi `app_runtime` hak INSERT di `tenants`: status dan kolom baru nanti ikut terbuka untuk ditulis aplikasi.
- Membuat akun dulu lalu memverifikasi email: orang lain bisa menduduki alamat yang bukan miliknya (#289).
