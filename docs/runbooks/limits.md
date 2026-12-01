# Runbook — Batas layanan pihak ketiga (paket gratis)

Catat batas yang memengaruhi desain/operasi. Verifikasi ulang di situs penyedia sebelum mengandalkan angka.

## Resend (email transaksional) — dipilih PO 1 Des 2026 (#59)

| Item | Nilai |
|---|---|
| Paket gratis | 3.000 email/bulan, 100/hari — **verifikasi ulang di resend.com/pricing** (tidak dapat diverifikasi dari sesi agent) |
| Dampak | Reset password + pemberitahuan password diubah = 2 email per pemulihan. Batas harian 100 dapat tercapai bila ada lonjakan permintaan reset; email lewat batas ditolak API (429) dan di-retry outbox sampai kedaluwarsa. |
| Pemantauan | Baris `email_outbox` berstatus `dead`/`pending` menumpuk = periksa kuota & `last_error` (teredaksi). |
| Syarat | Domain pengirim terverifikasi (DNS SPF/DKIM) dan `MAIL_FROM` memakai domain itu. |

Lihat `docs/runbooks/email.md` untuk konfigurasi dan penjadwalan pengirim outbox.
