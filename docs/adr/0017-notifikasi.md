# ADR 0017 — Notifikasi in-app & email (bagian A: backend)

**Status:** Diusulkan · **Kebutuhan:** CORE-NTF-01, 02, 04 (PRD §7.10) · **Issue:** #17

## Konteks
Modul domain perlu memberi tahu user (lonceng in-app, email) sesuai preferensi per jenis event dan per
kanal, dengan jam tenang menurut zona waktu user. Infrastruktur `JobQueue`, `Mailer`/`email_outbox`, dan
`Realtime` sudah ada (ADR 0005, #59). Nomor 0016 dipakai PR #101.

## Keputusan
1. **Skema (migrasi 0015)**, semua BaseRecord + RLS FORCE standar, `app_runtime` hanya SELECT/INSERT/UPDATE:
   `notifications` (user_id, event_type, payload JSONB, link, read_at; `__audit_disabled__` karena volume
   tinggi), `notification_preferences` (user × event_type × kanal `in_app|email`, `enabled`; unik parsial),
   `notification_settings` (jam tenang `quiet_start`/`quiet_end` waktu lokal + `timezone`; satu baris per user;
   start & end terisi bersama atau kosong bersama).
2. **Isolasi per user di repository, bukan RLS.** RLS per-user membutuhkan GUC `app.user_id` (ubah inti
   tenancy/model keamanan = gerbang PO) dan meta-test mewajibkan kebijakan tenant standar. Maka
   `NotificationRepository` tidak punya metode tanpa `user_id`; baris milik user lain (tenant sama atau
   lain) = `None` -> 404. Metode generik `TenantRepository` (get/list/update/soft_delete/create) dimatikan
   (`NotImplementedError`) dan meta-test melarang query model notifikasi di luar `repositories.py`.
   RLS per-user (GUC `app.user_id`) ditunda sebagai opsi untuk PO. Tenant tetap dijaga RLS + filter ORM. Semua rute API memakai `ctx.user_id`
   (tanpa parameter user).
3. **Tanpa permission (keputusan PO 30 Des 2026, #377):** setiap anggota aktif boleh membaca, menandai, dan mengatur
   notifikasinya sendiri (`require_member`). Sebelumnya butuh `core.notifications.view|edit`, yang hanya dimiliki
   Owner/Admin, sehingga role lain menerima email yang tidak bisa mereka matikan. Kedua kode itu dilepas dari registry;
   sisanya di role lama diabaikan dan terbuang saat role disimpan. Menunya memakai `MenuItem.everyone`, khusus untuk
   halaman atas data pemanggil sendiri. Isolasi antar-anggota tetap di repository (butir 2) dan diuji per rute.
4. **Registry jenis event** (`events.py`, deny unknown -> 422 `notification.event_unknown`): kunci
   `modul.nama`, templat judul/isi `id`+`en`, default kanal, opsi `bypass_quiet_hours`. Modul domain
   mendaftarkan jenisnya sendiri. Bawaan: `system.announcement`.
5. **`NotificationService.notify(event_type, recipient_user_ids, payload, link=, lang=)`** (tidak commit):
   penerima disaring ke member aktif tenant (lewat `iam.services.active_member_ids`); in_app aktif ->
   baris `notifications` + event Realtime di `t/<tenant>/user/<user>/notifications` (polling cukup);
   email aktif -> job `notifications.send_email` lewat `JobQueue`. Tanpa baris preferensi = default
   registry. `link` hanya path relatif (anti open-redirect), payload <= 4 KB.
6. **Email via outbox yang ada:** handler job memeriksa ulang member aktif + preferensi email SAAT KIRIM
   (preferensi dimatikan selama penundaan = tanpa email), merender judul/isi sesuai `lang`, lalu
   `enqueue_email` templat `notifications.event`; dispatcher outbox mengirim lewat `Mailer`.
   **Hanya alamat terbukti (#372):** alamat diambil lewat `iam.services.proven_member_email`. Akun dari tautan undangan
   salinan belum membuktikan alamatnya, jadi hanya menerima notifikasi di aplikasi sampai pemiliknya mereset kata sandi;
   halaman preferensi menjelaskannya (`email_verified`). Tidak ada tautan "verifikasi email" terpisah: pembuat akun bisa
   memancing pemilik alamat mengkliknya, dan akunnya terbukti tanpa kata sandi dan MFA-nya lepas.
   Nilai payload di email lewat `core.plain_name`, kecuali kunci `EventType.ours` (teks kami sendiri).
   **Batas email harian (#397):** 50 per kotak surat, 5 per tenant Trial, dan 10 untuk semua tenant Trial bersama-sama
   (`TRIAL_NOTIFICATION_EMAILS_PER_DAY`). Tenant yang paketnya tidak `active` dihitung seperti Trial. Di atas batas hanya
   emailnya yang tidak dikirim; anggota yang mematikan kanal aplikasi untuk jenis itu mendapat notifikasinya di aplikasi.
   Pengingat dan pengumuman dari platform (`EventType.from_platform`) tidak dibatasi. Email notifikasi dikirim setelah email
   reset kata sandi dan keamanan (`yields=True`). Sisa risiko: tenant berbayar belum punya batas per tenant.
7. **Jam tenang:** fungsi murni `quiet_hours_end(now, start, end, tz)`; jendela `[start, end)` boleh melewati
   tengah malam; `run_at` job = akhir jendela (UTC). In-app tetap langsung. **Zona waktu:** belum ada kolom
   timezone di `users`, jadi zona disimpan di `notification_settings.timezone`; bila kosong dipakai default
   terdokumentasi `Asia/Jakarta`. Bila kelak ada preferensi zona user, cukup mengganti sumbernya.
8. **API `/api/v1/notifications`:** `GET` (kursor id UUIDv7 menurun, `unread_only`), `GET /unread-count`,
   `POST /{id}/read`, `POST /read-all`, `GET|PUT /preferences`, `GET|PUT /quiet-hours`. Judul/isi dirender di
   server dari `Accept-Language` (`id` default).

## Konsekuensi
- **Rencana:** outbox transaksional untuk enqueue job email (agar rollback aksi domain membatalkan email);
  sampai itu ada, `notify` WAJIB dipanggil setelah commit aksi domain.
- Enqueue job memakai transaksi sendiri (belum outbox transaksional): pemanggil `notify` sebaiknya
  memanggilnya setelah commit aksi domain; event Realtime hanya pemicu muat ulang sehingga aman bila
  transaksi di-rollback.
- **Notifikasi lama tetap terbaca setelah akses penerimanya dicabut** (#383): isinya kode dokumen, nama pengaju, dan
  tautan, dan sudah pernah sampai ke orang yang sama (juga lewat email). Dokumennya sendiri tetap ditolak saat dibuka.
- Perubahan preferensi dan jam tenang diserialkan per pengguna dan dibatasi 120 per jam, karena masing-masing menulis audit.
- Tidak ada penghapusan/retensi notifikasi lama (soft delete tersedia; pembersihan = tugas lanjutan).
- Test harness isolasi diperluas: `SeedEnv.user_id` (data milik pemanggil kontrol) dan mode
  `cross_tenant="self"` untuk rute yang hanya bekerja atas data pemanggil sendiri (dibuktikan lewat `intact`).

## Alternatif
- RLS per-user dengan GUC `app.user_id`: isolasi lebih dalam, tetapi mengubah inti tenancy; ditunda.
- Mengirim email langsung dari `notify` tanpa job: tidak bisa menunda ke akhir jam tenang.
- Kolom timezone di `users`: perubahan skema tabel global di luar lingkup; ditunda.
