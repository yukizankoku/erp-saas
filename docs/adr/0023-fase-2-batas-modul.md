# ADR 0023 — Fase 2: batas modul, data bersama, dan jalur jurnal

**Status:** Diusulkan (31 Des 2026) · **Kebutuhan:** PRD §8.1–8.6, §13 Fase 2 · **Issue:** #23 ·
**Rujukan:** ADR 0004, 0011, 0016, 0018, 0021

## Konteks
Fase 2 selesai bila penjualan sampai pelunasan dan pembelian sampai pembayaran membentuk jurnal yang benar, dan laporan
keuangannya seimbang. Itu melibatkan tujuh modul yang saling memakai. Batasnya perlu ditetapkan sebelum tabel pertama
dibuat, karena memindahkan kepemilikan data antar-modul sesudahnya berarti migrasi data.

## Keputusan

### 1. Modul dan pemilik data

| Modul | Memiliki | Boleh memakai |
|---|---|---|
| `products` | kategori, satuan, produk, satuan dan barcode per produk | `org` |
| `contacts` | pelanggan dan vendor (satu master, MD-01), alamat, termin | `org` |
| `accounting` | bagan akun, periode, jurnal, pajak, pemetaan akun, **tagihan pelanggan dan vendor** | `org`, `currency`, `contacts`, `products` |
| `inventory` | lokasi, pergerakan stok, lapisan nilai persediaan, opname | `products`, `accounting` |
| `purchasing` | permintaan, pesanan pembelian, pencocokan tiga arah | `inventory`, `accounting` |
| `sales` | daftar harga, penawaran, pesanan penjualan, limit kredit | `inventory`, `accounting` |
| `finance` | kas dan bank, penerimaan, pembayaran, kas kecil | `accounting` |

- Panahnya satu arah: `accounting` tidak mengenal `sales` atau `inventory`. Modul bawah menyimpan asal dokumen sebagai jenis
  dan id, tanpa FK dan tanpa membaca tabelnya.
- Tagihan ada di `accounting`, bukan di `sales` dan `purchasing`: umur piutang, pajak, dan pelunasan memakai satu bentuk.
  `sales` dan `purchasing` membuatnya lewat service publik.
- Modul **Kontak** dikembangkan menjadi master partner. Tidak dibuat modul partner kedua.

### 2. Data per perusahaan
- Produk, kontak, dan semua transaksi milik satu perusahaan. Akun, pajak, dan nilai persediaan berbeda per perusahaan, dan
  pengguna yang hanya memegang satu perusahaan tidak boleh melihat data perusahaan lain.
- Kategori dan satuan berlaku untuk seluruh tenant.
- Tenant dengan beberapa perusahaan menyalin produk lewat ekspor dan impor. Berbagi produk antar-perusahaan ditinjau
  bersama transaksi antar-perusahaan (CORE-ORG-07, P3).

### 3. Satuan dan konversi
- Satuan dasar tidak punya induk. Satuan turunan menunjuk satu satuan dasar dan menyebut isinya (`1 lusin = 12 pcs`).
  Hanya satu tingkat, jadi tidak ada rantai atau siklus.
- Isi kemasan yang berbeda per produk (`1 karton = 24` untuk produk A, `40` untuk produk B) disimpan di produknya, dan
  mengalahkan konversi umum.
- Isi per produk adalah sumber daya `products.product_unit` (#421): satuannya harus turunan satuan stok produk, dan
  selama barisnya ada (juga di Recycle Bin) satuan stok produk serta dasar satuannya tidak bisa diganti.
- Satu barcode menunjuk satu produk dan satuan dalam satu perusahaan, lintas `products` dan `products_product_units`.
  Dijaga trigger database dengan kunci advisory, karena satu indeks unik tidak bisa mencakup dua tabel.
- Modul lain mengonversi lewat `products/conversion.py` (6 desimal). Konversi yang tidak kembali persis ke jumlah
  semula ditolak. Yang lolos bisa berbeda paling banyak 0,0000005 dari hasil kali tepatnya, karena pembulatan 6 desimal.
- Setiap baris ber-barcode menahan satu kunci sampai transaksinya selesai. Impor besar serentak bisa menghabiskan tabel kunci
  PostgreSQL (uji: 10.000 kunci lolos, 15.000 gagal dengan konfigurasi bawaan).
- Stok selalu dicatat dalam satuan dasar produk. Dokumen menyimpan satuan, isi, dan jumlah dasarnya saat dibuat, jadi
  perubahan konversi tidak mengubah dokumen lama.

### 4. Jurnal hanya lewat satu pintu
- Satu-satunya penulis jurnal otomatis adalah service publik `accounting`, dipanggil **dalam transaksi yang sama** dengan
  dokumen asalnya: dokumen dan jurnalnya tersimpan bersama atau batal bersama. Event asinkron ditolak untuk ini, karena
  dokumen bisa terposting tanpa jurnal selama antreannya macet.
- Service menolak jurnal yang tidak seimbang dalam mata uang fungsional, tanggal di periode terkunci, akun nonaktif, dan
  asal yang sama dua kali (idempoten per jenis, id, dan kejadian).
- Bagan akun bertingkat: induk selalu akun kelompok dengan kelompok jenis yang sama (aset, liabilitas, ekuitas,
  pendapatan, beban), paling dalam 6 tingkat. Jurnal hanya memakai akun yang bukan kelompok.
- Periode ditutup dengan **satu tanggal kunci per perusahaan**, selalu akhir bulan: menutup satu bulan ikut menutup semua
  bulan sebelumnya. Menutup dan membuka kembali adalah izin terpisah, dan membuka kembali wajib dengan alasan. Setiap
  posting memanggil `ensure_period_open` dalam transaksinya, sehingga penutupan menunggu posting yang sudah lolos.
- Modul asal mengirim **peran akun** (mis. piutang, persediaan, PPN keluaran), bukan akunnya. Pemetaan peran ke akun
  dikonfigurasi per perusahaan, dan bisa dibuat khusus per kategori produk atau pajak.
- Keseimbangan dan larangan mengubah jurnal terposting juga dijaga trigger database, karena penjaga ORM tidak melihat SQL
  langsung (ADR 0021 §10).
- Koreksi hanya lewat jurnal balik.
- Alur posting (`JournalService`): simpan draft dan barisnya, ambil nomor seri `accounting.journal` (periode seri
  mengikuti tanggal jurnal) paling akhir, lalu satu UPDATE menjadi `posted`. Trigger menolak jurnal yang lahir
  terposting, tidak seimbang, kurang dari dua baris, memakai akun kelompok, atau diubah sesudah terposting.
- Urutan kunci: jurnal asli (hanya pembalikan), periode (berbagi), `accounts` (berbagi), indeks unik jurnal, seri dan
  counter nomor, baris akun. Mengubah peran akun, atau mengubah/menghapus akun, mengambil `accounts` eksklusif sebelum
  memeriksa.
- Jurnal balik menukar debit dan kredit persis, sekali saja, bertanggal tidak sebelum aslinya, di periode terbuka, dan
  tetap bisa memakai akun yang kini nonaktif. Asalnya kosong (tautannya `reversal_of_id`) dan tidak bisa dibalik lagi.
- Posting yang gagal dibatalkan utuh (savepoint), walau pemanggil menangkap galatnya. Asal yang jurnalnya sudah dibalik
  diposting ulang dengan kejadian lain.
- Trigger tidak memeriksa periode, akun nonaktif, atau perubahan akun yang sudah dipakai; itu tugas service.
- Akses ke perusahaan dan cabang diperiksa pemanggil; kunci periode, akun, dan peran dibaca tanpa scope pengguna.
- API jurnal manual (ADR 0024 §7) butuh akses ke seluruh perusahaan. Jurnal dari modul lain hanya bisa dibaca di sana;
  koreksinya lewat dokumen asalnya.
- Baru mata uang fungsional; jurnal bermata uang asing menyusul, begitu juga pemetaan peran per kategori produk atau
  pajak.

### 5. Dokumen dengan baris
Penawaran, pesanan, penerimaan, tagihan, dan jurnal semuanya punya baris. Polanya dibuat sekali di generator dan satu
komponen isian baris di web, sebelum modul dokumen pertama. Aturan kuncinya sudah ada di ADR 0021 §10; rancangannya di [ADR 0024](0024-dokumen-dengan-baris.md).

### 6. Urutan
Data bersama → akun dan jurnal → dokumen dengan baris → gudang dan nilai persediaan → pembelian → penjualan → kas dan
pelunasan → cetak, laporan, dan dashboard. Setiap tahap bisa dirilis sendiri. Daftar kerjanya di milestone Fase 2.

## Konsekuensi
- `accounting` menjadi modul yang paling banyak dipakai: perubahannya wajib menjalankan suite penuh dan review keamanan.
- Posting menahan kunci lebih lama karena jurnal ditulis dalam transaksi dokumen. Nomor seri tetap diambil paling akhir.
- Tarif pajak dan template akun perlu diperiksa akuntan sebelum rilis pertama; sistem hanya menyediakan konfigurasinya.

## Alternatif yang ditolak
- **Produk per tenant dengan pengaturan per perusahaan:** pengguna satu perusahaan melihat produk perusahaan lain, dan setiap
  aturan harus menggabungkan dua tabel. Manfaatnya baru terasa pada transaksi antar-perusahaan (P3).
- **Tagihan di `sales` dan `purchasing`:** pelunasan, umur piutang, dan rekap pajak harus menggabungkan dua bentuk data.
- **Kategori satuan bertingkat** (gaya Odoo): satu konsep lagi untuk pengguna, tanpa kebutuhan yang belum tertutup di §3.
