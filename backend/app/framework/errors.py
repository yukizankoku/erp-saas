"""Error Record Framework dan handler FastAPI-nya (ADR 0004 §7).

Respons berbentuk Problem Details (RFC 9457, `application/problem+json`) dengan `code` stabil
untuk klien dan pesan i18n id+en (dipilih dari `Accept-Language`, default `id`). Pesan dipindah
ke paket i18n bersama saat P1-17 tersedia.
"""

from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any, NamedTuple

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError

from app.core.security.field_crypto import FieldCryptoUnavailable

PROBLEM_JSON = "application/problem+json"
DEFAULT_LANGUAGE = "id"
_SUPPORTED_LANGUAGES = ("id", "en")

_MESSAGES: dict[str, dict[str, tuple[str, str]]] = {
    # code → bahasa → (title, detail)
    "record.not_found": {
        "id": ("Data tidak ditemukan", "Data yang diminta tidak ada atau sudah dihapus."),
        "en": ("Record not found", "The requested record does not exist or has been deleted."),
    },
    "record.version_conflict": {
        "id": (
            "Konflik versi data",
            "Data telah diubah oleh pengguna lain. Muat ulang lalu coba lagi.",
        ),
        "en": (
            "Record version conflict",
            "The record was changed by someone else. Reload it and try again.",
        ),
    },
    "record.conflict": {
        # Sengaja generik: id yang sama milik tenant sendiri maupun tenant lain → pesan identik.
        "id": (
            "ID data sudah dipakai",
            "ID data ini sudah digunakan. Periksa apakah data sudah tersimpan, "
            "atau buat dengan ID baru.",
        ),
        "en": (
            "Record ID already in use",
            "This record ID is already in use. Check whether it was already saved, "
            "or create it with a new ID.",
        ),
    },
    "record.reference_invalid": {
        # Sengaja generik: referensi tak ada ≡ milik tenant lain (tanpa oracle keberadaan).
        "id": (
            "Referensi data tidak valid",
            "Data yang dirujuk tidak ditemukan. Periksa kembali isian yang merujuk data lain.",
        ),
        "en": (
            "Invalid record reference",
            "The referenced record was not found. Check the fields that refer to other records.",
        ),
    },
    "record.field_invalid": {
        "id": ("Isian perlu diperbaiki", "Periksa isian yang ditandai, lalu simpan lagi."),
        "en": ("Some fields need fixing", "Check the marked fields, then save again."),
    },
    "record.line_unknown": {
        "id": (
            "Baris tidak dikenal",
            "Baris ini tidak ada di dokumen ini atau sudah dihapus. Muat ulang lalu coba lagi.",
        ),
        "en": (
            "Unknown line",
            "This line is not on this document or was deleted. Reload and try again.",
        ),
    },
    "record.line_duplicate": {
        "id": ("Baris ganda", "Baris yang sama dikirim lebih dari sekali."),
        "en": ("Duplicate line", "The same line was sent more than once."),
    },
    "record.lines_min": {
        "id": ("Baris kurang", "Tambahkan baris sebelum mengajukan dokumen ini."),
        "en": ("Not enough lines", "Add lines before submitting this document."),
    },
    "record.lines_max": {
        "id": ("Baris terlalu banyak", "Jumlah baris melebihi batas dokumen ini."),
        "en": ("Too many lines", "This document has more lines than allowed."),
    },
    "record.number_too_large": {
        "id": (
            "Angka terlalu besar",
            "Angka ini terlalu besar. Kecilkan isian yang menentukannya.",
        ),
        "en": ("Number too large", "This number is too large. Lower the values it comes from."),
    },
    "record.value_taken": {
        "id": ("Nilai sudah dipakai", "Nilai ini sudah dipakai data lain. Gunakan nilai lain."),
        "en": ("Value already in use", "Another record already uses this value. Use another one."),
    },
    "accounting.parent_not_group": {
        "id": ("Bukan akun kelompok", "Pilih akun kelompok sebagai induknya."),
        "en": ("Not a group account", "Choose a group account as the parent."),
    },
    "accounting.parent_other_class": {
        "id": (
            "Kelompok berbeda",
            "Induk dan akun ini harus sama-sama aset, liabilitas, ekuitas, pendapatan, atau beban.",
        ),
        "en": (
            "Different kind",
            "The parent and this account must both be assets, liabilities, equity, income, or "
            "expenses.",
        ),
    },
    "accounting.parent_loop": {
        "id": ("Induk berputar", "Akun ini tidak bisa berada di bawah dirinya sendiri."),
        "en": ("Circular parent", "An account cannot be placed under itself."),
    },
    "accounting.too_many_levels": {
        "id": ("Terlalu banyak tingkat", "Susunan akun paling dalam 6 tingkat."),
        "en": ("Too many levels", "The chart of accounts can be at most 6 levels deep."),
    },
    "accounting.group_has_children": {
        "id": (
            "Masih punya akun di bawahnya",
            "Akun ini punya akun di bawahnya (termasuk yang ada di Recycle Bin), jadi harus "
            "tetap menjadi akun kelompok.",
        ),
        "en": (
            "Still has accounts under it",
            "This account has accounts under it (including those in the Recycle Bin), so it "
            "must stay a group account.",
        ),
    },
    "accounting.children_other_class": {
        "id": (
            "Akun di bawahnya berbeda kelompok",
            "Akun di bawahnya (termasuk yang ada di Recycle Bin) berbeda kelompok. Pindahkan "
            "dulu akun itu.",
        ),
        "en": (
            "Accounts under it are of a different kind",
            "The accounts under it (including those in the Recycle Bin) are of a different "
            "kind. Move them first.",
        ),
    },
    "accounting.period_locked": {
        "id": ("Periode sudah ditutup", "Periode akuntansi pada tanggal ini sudah ditutup."),
        "en": ("Period closed", "The accounting period on this date is closed."),
    },
    "accounting.month_end_required": {
        "id": ("Bukan akhir bulan", "Periode ditutup sampai hari terakhir suatu bulan."),
        "en": ("Not a month end", "A period closes on the last day of a month."),
    },
    "accounting.period_not_ended": {
        "id": ("Bulan belum berakhir", "Bulan ini belum berakhir, jadi belum bisa ditutup."),
        "en": ("Month not ended", "This month has not ended yet, so it cannot be closed."),
    },
    "accounting.period_already_closed": {
        "id": ("Sudah ditutup", "Periode ini sudah ditutup."),
        "en": ("Already closed", "This period is already closed."),
    },
    "accounting.period_not_closed": {
        "id": ("Belum ditutup", "Periode ini belum ditutup."),
        "en": ("Not closed", "This period is not closed."),
    },
    "accounting.accounts_exist": {
        "id": (
            "Akun sudah ada",
            "Template hanya bisa dipasang selama perusahaan ini belum punya akun.",
        ),
        "en": (
            "Accounts already exist",
            "A template can only be installed while this company has no accounts.",
        ),
    },
    "accounting.entries_too_few": {
        "id": ("Baris kurang", "Jurnal butuh minimal dua baris."),
        "en": ("Not enough lines", "A journal needs at least two lines."),
    },
    "accounting.unbalanced": {
        "id": ("Jurnal tidak seimbang", "Total debit harus sama dengan total kredit."),
        "en": ("Journal not balanced", "Total debit must equal total credit."),
    },
    "accounting.amount_invalid": {
        "id": ("Nominal tidak valid", "Tiap baris berisi debit atau kredit, lebih dari nol."),
        "en": ("Invalid amount", "Each line has a debit or a credit, greater than zero."),
    },
    "accounting.amount_precision": {
        "id": ("Desimal terlalu banyak", "Nominal paling banyak 4 angka di belakang koma."),
        "en": ("Too many decimals", "An amount has at most 4 decimal places."),
    },
    "accounting.amount_range": {
        "id": ("Nominal terlalu besar", "Nominal melebihi batas yang bisa disimpan."),
        "en": ("Amount too large", "The amount exceeds what can be stored."),
    },
    "accounting.account_group": {
        "id": ("Akun kelompok", "Akun kelompok tidak bisa dipakai. Pilih akun di bawahnya."),
        "en": ("Group account", "A group account cannot be used. Choose an account under it."),
    },
    "accounting.account_inactive": {
        "id": ("Akun tidak dipakai lagi", "Pilih akun yang masih aktif."),
        "en": ("Inactive account", "Choose an active account."),
    },
    "accounting.account_used": {
        "id": (
            "Akun sudah dipakai jurnal",
            "Jenis dan status kelompok akun yang sudah dipakai jurnal tidak bisa diubah.",
        ),
        "en": (
            "Account used by journals",
            "The type and group setting of an account used by journals cannot be changed.",
        ),
    },
    "accounting.account_mapped": {
        "id": (
            "Akun dipakai sebagai peran",
            "Akun ini dipakai pada pemetaan akun. Ganti dulu pemetaannya.",
        ),
        "en": (
            "Account mapped to a role",
            "This account is used in the account mapping. Change the mapping first.",
        ),
    },
    "accounting.role_unknown": {
        "id": ("Peran akun tidak dikenal", "Peran akun ini tidak ada."),
        "en": ("Unknown account role", "This account role does not exist."),
    },
    "accounting.role_unmapped": {
        "id": (
            "Peran akun belum diatur",
            "Pilih dulu akun untuk peran ini di pemetaan akun perusahaan.",
        ),
        "en": (
            "Account role not set",
            "Choose an account for this role in the company's account mapping first.",
        ),
    },
    "accounting.role_account_type": {
        "id": ("Jenis akun tidak cocok", "Jenis akun ini tidak cocok untuk peran tersebut."),
        "en": ("Wrong account type", "This account type does not fit the role."),
    },
    "accounting.source_invalid": {
        "id": (
            "Dokumen asal tidak valid",
            "Jenis dan kejadian dokumen asal wajib diisi, maksimal 64 karakter.",
        ),
        "en": (
            "Invalid source document",
            "The source type and event are required, at most 64 characters.",
        ),
    },
    "accounting.source_posted": {
        "id": ("Sudah dijurnal", "Dokumen ini sudah punya jurnal untuk kejadian tersebut."),
        "en": ("Already journaled", "This document already has a journal for this event."),
    },
    "accounting.already_reversed": {
        "id": ("Sudah dibalik", "Jurnal ini sudah punya jurnal balik."),
        "en": ("Already reversed", "This journal already has a reversal."),
    },
    "accounting.journal_not_posted": {
        "id": ("Jurnal belum diposting", "Hanya jurnal terposting yang bisa dibalik."),
        "en": ("Journal not posted", "Only a posted journal can be reversed."),
    },
    "accounting.journal_has_source": {
        "id": (
            "Jurnal dari dokumen lain",
            "Jurnal ini dibuat oleh dokumen lain atau merupakan jurnal balik, jadi tidak bisa "
            "diubah atau dibalik di sini.",
        ),
        "en": (
            "Journal from another document",
            "This journal comes from another document or is a reversal, so it cannot be changed "
            "or reversed here.",
        ),
    },
    "accounting.series_missing": {
        "id": (
            "Seri nomor jurnal belum ada",
            "Buat dulu seri penomoran aktif dengan jenis dokumen accounting.journal di menu "
            "Penomoran Dokumen.",
        ),
        "en": (
            "No journal number series",
            "Create an active number series for document type accounting.journal in Document "
            "Numbering first.",
        ),
    },
    "accounting.reversal_of_reversal": {
        "id": ("Jurnal balik", "Jurnal balik tidak bisa dibalik. Buat jurnal baru."),
        "en": ("Reversal journal", "A reversal cannot be reversed. Create a new journal."),
    },
    "accounting.reversal_before_entry": {
        "id": (
            "Tanggal terlalu awal",
            "Tanggal jurnal balik tidak boleh sebelum tanggal jurnal aslinya.",
        ),
        "en": ("Date too early", "A reversal cannot be dated before the original journal."),
    },
    "products.factor_without_base": {
        "id": ("Isi tanpa satuan dasar", "Isi hanya untuk satuan yang punya satuan dasar."),
        "en": (
            "Quantity without a base unit",
            "Only a unit that has a base unit can have a quantity.",
        ),
    },
    "products.factor_required": {
        "id": ("Isi belum diisi", "Isi jumlahnya dalam satuan dasar, misalnya 12 untuk lusin."),
        "en": (
            "Quantity missing",
            "Enter how many base units it holds, for example 12 for a dozen.",
        ),
    },
    "products.base_unit_invalid": {
        "id": (
            "Bukan satuan dasar",
            "Pilih satuan yang tidak punya satuan dasar sendiri, dan bukan satuan ini.",
        ),
        "en": (
            "Not a base unit",
            "Choose a unit that has no base unit of its own, and not this unit.",
        ),
    },
    "products.unit_is_base": {
        "id": (
            "Satuan ini dipakai sebagai dasar",
            "Satuan ini dipakai sebagai dasar oleh satuan lain atau oleh produk (termasuk yang ada "
            "di Recycle Bin), jadi harus tetap menjadi satuan dasar.",
        ),
        "en": (
            "This unit is a base unit",
            "Other units or products use this unit as their base (including those in the Recycle "
            "Bin), so it must stay a base unit.",
        ),
    },
    "products.stock_unit_invalid": {
        "id": (
            "Bukan satuan dasar",
            "Stok dicatat dalam satuan dasar. Pilih satuan yang tidak punya satuan dasar sendiri.",
        ),
        "en": (
            "Not a base unit",
            "Stock is kept in a base unit. Choose a unit that has no base unit of its own.",
        ),
    },
    "products.unit_other_kind": {
        "id": (
            "Satuan tidak sejenis",
            "Pilih satuan turunan dari satuan stok produk ini, mis. lusin untuk stok dalam pcs.",
        ),
        "en": (
            "Unit of another kind",
            "Choose a unit derived from this product's stock unit, for example dozen for pcs.",
        ),
    },
    "products.unit_has_product_units": {
        "id": (
            "Produk punya satuan kemasan",
            "Satuan stok tidak bisa diganti selama produk ini punya satuan produk, termasuk yang "
            "ada di Recycle Bin.",
        ),
        "en": (
            "Product has product units",
            "The stock unit cannot change while this product has product units, including those "
            "in the Recycle Bin.",
        ),
    },
    "products.unit_in_product_unit": {
        "id": (
            "Satuan ini dipakai satuan produk",
            "Satuan dasarnya tidak bisa diubah selama dipakai satuan produk, termasuk yang ada di "
            "Recycle Bin.",
        ),
        "en": (
            "Unit used by product units",
            "Its base unit cannot change while product units use it, including those in the "
            "Recycle Bin.",
        ),
    },
    "products.quantity_not_exact": {
        "id": (
            "Jumlah tidak bisa dikonversi tepat",
            "Hasil konversinya tidak bisa disimpan dalam 6 angka desimal tanpa mengubah jumlah.",
        ),
        "en": (
            "Quantity cannot be converted exactly",
            "The result cannot be kept in 6 decimals without changing the quantity.",
        ),
    },
    "products.quantity_out_of_range": {
        "id": ("Jumlah di luar batas", "Jumlahnya terlalu besar atau bukan angka."),
        "en": ("Quantity out of range", "The quantity is too large or not a number."),
    },
    "record.precondition_required": {
        "id": (
            "Versi data wajib dikirim",
            "Kirim header If-Match berisi versi data yang Anda lihat (mis. If-Match: 3).",
        ),
        "en": (
            "Record version required",
            "Send an If-Match header with the record version you saw (e.g. If-Match: 3).",
        ),
    },
    "org.logo_missing": {
        "id": ("Logo belum diunggah", "Berkas logo belum ada di penyimpanan. Unggah ulang."),
        "en": ("Logo not uploaded", "The logo file is not in storage. Upload it again."),
    },
    "org.logo_too_large": {
        "id": ("Logo terlalu besar", "Ukuran logo maksimal 1 MB."),
        "en": ("Logo too large", "The logo must be at most 1 MB."),
    },
    "org.logo_type_not_allowed": {
        "id": ("Jenis logo tidak diizinkan", "Logo harus berupa gambar PNG, JPEG, atau WebP."),
        "en": ("Logo type not allowed", "The logo must be a PNG, JPEG or WebP image."),
    },
    "org.code_conflict": {
        "id": (
            "Kode sudah dipakai",
            "Kode ini sudah digunakan oleh data lain. Gunakan kode berbeda.",
        ),
        "en": (
            "Code already in use",
            "This code is already used by another record. Use another code.",
        ),
    },
    "storage.url_invalid": {
        # Sengaja generik: penyebab (tanda tangan, kedaluwarsa, kunci) tak dibedakan.
        "id": ("Tautan berkas tidak berlaku", "Minta tautan baru lalu coba lagi."),
        "en": ("Invalid file link", "Request a new link and try again."),
    },
    "request.body_too_large": {
        "id": ("Data terlalu besar", "Ukuran data yang dikirim melebihi batas."),
        "en": ("Request too large", "The submitted data exceeds the size limit."),
    },
    "storage.body_too_large": {
        "id": ("Berkas terlalu besar", "Ukuran berkas melebihi batas unggahan."),
        "en": ("File too large", "The file exceeds the upload limit."),
    },
    "attachment.parent_forbidden": {
        "id": ("Akses ditolak", "Anda tidak berhak mengelola lampiran pada data ini."),
        "en": ("Access denied", "You are not allowed to manage attachments on this record."),
    },
    "attachment.too_large": {
        "id": ("Berkas terlalu besar", "Ukuran berkas melebihi batas per berkas."),
        "en": ("File too large", "The file exceeds the per-file size limit."),
    },
    "attachment.pending_limit": {
        "id": (
            "Terlalu banyak unggahan berjalan",
            "Selesaikan unggahan yang sedang berjalan atau coba lagi nanti.",
        ),
        "en": (
            "Too many uploads in progress",
            "Finish your uploads in progress or try again later.",
        ),
    },
    "attachment.rate_limited": {
        "id": (
            "Terlalu sering mengunggah",
            "Tunggu sebentar sebelum mengunggah berkas lagi.",
        ),
        "en": (
            "Uploading too often",
            "Wait a moment before uploading more files.",
        ),
    },
    "attachment.type_not_allowed": {
        "id": ("Jenis berkas tidak diizinkan", "Isi berkas bukan jenis yang diizinkan."),
        "en": ("File type not allowed", "The file content is not an allowed type."),
    },
    "attachment.rejected": {
        "id": (
            "Lampiran ditolak",
            "Berkas ditolak dan telah dihapus. Unggah ulang berkas yang valid.",
        ),
        "en": ("Attachment rejected", "The file was rejected and removed. Upload a valid file."),
    },
    "attachment.parent_approved": {
        "id": (
            "Data sudah disetujui",
            "Berkas pada data yang sudah disetujui tidak bisa dihapus.",
        ),
        "en": ("Record already approved", "Files on an approved record cannot be deleted."),
    },
    "attachment.not_pending": {
        "id": (
            "Lampiran belum diunggah",
            "Berkas belum ada di penyimpanan atau unggahan kedaluwarsa.",
        ),
        "en": (
            "Attachment not uploaded",
            "The file is not in storage yet or the upload has expired.",
        ),
    },
    "imx.file_too_large": {
        "id": ("Berkas terlalu besar", "Ukuran berkas impor melebihi batas yang diizinkan."),
        "en": ("File too large", "The import file exceeds the allowed size."),
    },
    "imx.zip_bomb": {
        "id": (
            "Berkas ditolak",
            "Struktur berkas tidak aman (ukuran terurai atau rasio kompresi).",
        ),
        "en": ("File rejected", "The file structure is unsafe (uncompressed size or ratio)."),
    },
    "imx.too_complex": {
        "id": (
            "Berkas terlalu rumit",
            "Berkas berisi terlalu banyak sel atau gaya. Salin datanya ke template, lalu "
            "coba lagi.",
        ),
        "en": (
            "File too complex",
            "The file has too many cells or styles. Copy the data into the template, then retry.",
        ),
    },
    "imx.upload_timeout": {
        "id": ("Unggahan terlalu lama", "Berkas tidak selesai diterima. Coba lagi."),
        "en": ("Upload timed out", "The file was not received in time. Try again."),
    },
    "imx.too_many_rows": {
        "id": (
            "Baris terlalu banyak",
            "Jumlah baris melebihi batas per paket impor. Pecah berkas.",
        ),
        "en": (
            "Too many rows",
            "The row count exceeds the per-package import limit. Split the file.",
        ),
    },
    "imx.unsupported_format": {
        "id": ("Format tidak didukung", "Gunakan berkas .xlsx atau .csv."),
        "en": ("Unsupported format", "Use an .xlsx or .csv file."),
    },
    "imx.invalid_file": {
        "id": ("Berkas tidak valid", "Berkas rusak, terenkripsi, atau tidak dapat dibaca."),
        "en": ("Invalid file", "The file is corrupt, encrypted or unreadable."),
    },
    "imx.field_too_large": {
        "id": ("Isian terlalu panjang", "Ada sel dengan isi melebihi batas panjang."),
        "en": ("Field too large", "A cell exceeds the maximum length."),
    },
    "notification.event_unknown": {
        "id": ("Jenis notifikasi tidak dikenal", "Jenis event notifikasi tidak terdaftar."),
        "en": ("Unknown notification type", "The notification event type is not registered."),
    },
    "view.name_conflict": {
        "id": ("Nama sudah dipakai", "Sudah ada tampilan bernama sama. Gunakan nama lain."),
        "en": ("Name already in use", "A view with this name already exists. Use another name."),
    },
    "view.limit_reached": {
        "id": (
            "Batas tampilan tercapai",
            "Maksimal 50 tampilan tersimpan per daftar. Hapus salah satu lalu coba lagi.",
        ),
        "en": (
            "View limit reached",
            "You can save at most 50 views per list. Delete one and try again.",
        ),
    },
    "export.too_many_rows": {
        "id": (
            "Data terlalu banyak",
            "Ekspor dibatasi 10.000 baris, atau lebih sedikit bila lebih dari 30 kolom."
            " Persempit dengan filter atau kurangi kolom, lalu coba lagi.",
        ),
        "en": (
            "Too many rows",
            "Exports are limited to 10,000 rows, or fewer with more than 30 columns."
            " Narrow the list with filters or remove columns, then retry.",
        ),
    },
    "export.busy": {
        "id": (
            "Ekspor lain sedang diproses",
            "Tunggu ekspor yang sedang berjalan selesai, lalu coba lagi.",
        ),
        "en": (
            "Another export is in progress",
            "Wait for the current export to finish, then retry.",
        ),
    },
    "export.rate_limited": {
        "id": ("Terlalu sering mengekspor", "Tunggu sebentar sebelum mengekspor lagi."),
        "en": ("Too many exports", "Wait a moment before exporting again."),
    },
    "import.busy": {
        "id": (
            "Berkas lain sedang diproses",
            "Tunggu impor atau ekspor yang sedang berjalan selesai, lalu coba lagi.",
        ),
        "en": (
            "Another file is in progress",
            "Wait for the current import or export to finish, then retry.",
        ),
    },
    "import.rate_limited": {
        "id": ("Terlalu sering mengimpor", "Tunggu sebentar sebelum mengimpor lagi."),
        "en": ("Too many imports", "Wait a moment before importing again."),
    },
    # Temuan per baris (`ImportReport.issues[].code`), selain kode `custom_field.item.*`.
    "import.item.duplicate": {
        "id": ("Kunci ganda", "Data yang sama sudah ada di baris sebelumnya dalam berkas ini."),
        "en": ("Duplicate key", "The same record already appears in an earlier row of this file."),
    },
    "import.item.not_found": {
        "id": ("Tidak ditemukan", "Kode atau nama ini tidak ditemukan atau tidak dapat diakses."),
        "en": ("Not found", "This code or name does not exist or is not accessible."),
    },
    "import.item.ambiguous": {
        "id": ("Ambigu", "Nama ini cocok dengan lebih dari satu data. Pakai kodenya."),
        "en": ("Ambiguous", "This name matches more than one record. Use its code."),
    },
    "import.item.formula": {
        "id": (
            "Hasil rumus belum ada",
            "Hasil rumus di sel ini belum tersimpan. Buka berkas di Excel, simpan, lalu impor "
            "lagi.",
        ),
        "en": (
            "Formula has no result",
            "The result of this formula is not saved. Open the file in Excel, save it, then import "
            "again.",
        ),
    },
    "import.item.invalid": {
        "id": ("Nilai tidak valid", "Nilai atau formatnya tidak valid untuk kolom ini."),
        "en": ("Invalid value", "The value or its format is not valid for this column."),
    },
    "list.field_not_allowed": {
        # Sengaja satu pesan untuk field tak dikenal / tak terekspos / tak berhak / tak ber-flag.
        "id": (
            "Field tidak diizinkan",
            "Field pada parameter ini tidak dapat dipakai untuk mengurutkan, menyaring, "
            "mengelompokkan, atau mencari.",
        ),
        "en": (
            "Field not allowed",
            "The field in this parameter cannot be used for sorting, filtering, grouping "
            "or searching.",
        ),
    },
    "request.invalid": {
        "id": ("Permintaan tidak valid", "Periksa kembali isian yang dikirim."),
        "en": ("Invalid request", "Check the submitted fields."),
    },
    # Autentikasi (ADR 0006): sengaja generik — tidak membedakan email tak terdaftar, password
    # salah, akun nonaktif, atau token yang dicabut/kedaluwarsa.
    "auth.invalid_credentials": {
        "id": ("Gagal masuk", "Email atau kata sandi salah."),
        "en": ("Sign-in failed", "Incorrect email or password."),
    },
    "auth.too_many_attempts": {
        "id": (
            "Terlalu banyak percobaan",
            "Terlalu banyak percobaan. Coba lagi beberapa saat lagi.",
        ),
        "en": ("Too many attempts", "Too many attempts. Please try again later."),
    },
    "auth.unauthenticated": {
        "id": ("Perlu masuk", "Sesi tidak valid atau sudah berakhir. Silakan masuk kembali."),
        "en": ("Sign-in required", "Your session is invalid or has ended. Please sign in again."),
    },
    "auth.invalid_reset_token": {
        "id": (
            "Tautan tidak valid",
            "Tautan atur ulang kata sandi tidak valid atau sudah kedaluwarsa. Minta tautan baru.",
        ),
        "en": (
            "Invalid link",
            "The password reset link is invalid or has expired. Request a new one.",
        ),
    },
    "auth.photo_too_large": {
        "id": ("Foto terlalu besar", "Ukuran foto maksimal 100 KB."),
        "en": ("Photo too large", "The photo must be at most 100 KB."),
    },
    "auth.photo_invalid": {
        "id": ("Foto tidak valid", "Foto harus berupa JPEG utuh, maksimal 512 piksel per sisi."),
        "en": (
            "Invalid photo",
            "Use a complete JPEG of at most 512 pixels per side.",
        ),
    },
    "auth.photo_not_found": {
        "id": ("Foto tidak ada", "Foto profil belum diunggah."),
        "en": ("Photo not found", "No profile photo has been uploaded."),
    },
    "auth.password_policy": {
        "id": (
            "Kata sandi tidak memenuhi syarat",
            "Kata sandi harus terdiri dari 12 sampai 128 karakter.",
        ),
        "en": ("Password does not meet the policy", "Password must be 12 to 128 characters long."),
    },
    "auth.csrf_header_missing": {
        "id": ("Permintaan ditolak", "Header pengaman permintaan tidak ditemukan."),
        "en": ("Request rejected", "The request protection header is missing."),
    },
    "auth.mfa_setup_required": {
        "id": (
            "Aktifkan autentikasi dua faktor",
            "Akun Anda wajib memakai autentikasi dua faktor. Selesaikan pendaftaran dulu.",
        ),
        "en": (
            "Set up two-factor authentication",
            "Your account requires two-factor authentication. Complete the setup first.",
        ),
    },
    "auth.mfa_invalid_challenge": {
        "id": (
            "Verifikasi tidak valid",
            "Sesi verifikasi tidak valid atau sudah berakhir. Masuk kembali.",
        ),
        "en": (
            "Invalid verification",
            "The verification session is invalid or has ended. Sign in again.",
        ),
    },
    "auth.mfa_invalid_code": {
        "id": ("Kode salah", "Kode verifikasi salah atau sudah tidak berlaku."),
        "en": ("Incorrect code", "The verification code is incorrect or no longer valid."),
    },
    "auth.mfa_reauth_failed": {
        "id": ("Verifikasi ulang gagal", "Kata sandi atau kode verifikasi salah."),
        "en": ("Re-authentication failed", "The password or verification code is incorrect."),
    },
    "auth.mfa_already_enabled": {
        "id": ("Sudah aktif", "Autentikasi dua faktor sudah aktif."),
        "en": ("Already enabled", "Two-factor authentication is already enabled."),
    },
    "auth.mfa_not_enabled": {
        "id": ("Belum aktif", "Autentikasi dua faktor belum aktif."),
        "en": ("Not enabled", "Two-factor authentication is not enabled."),
    },
    "auth.mfa_setup_not_started": {
        "id": (
            "Pendaftaran belum dimulai",
            "Mulai pendaftaran autentikasi dua faktor terlebih dahulu.",
        ),
        "en": ("Setup not started", "Start the two-factor authentication setup first."),
    },
    "auth.mfa_required_by_policy": {
        "id": ("Tidak dapat dinonaktifkan", "Autentikasi dua faktor diwajibkan untuk akun ini."),
        "en": ("Cannot be disabled", "Two-factor authentication is required for this account."),
    },
    "security.crypto_unavailable": {
        "id": ("Layanan tidak tersedia", "Fitur ini sementara tidak tersedia. Hubungi admin."),
        "en": ("Service unavailable", "This feature is temporarily unavailable. Contact an admin."),
    },
    # Otorisasi (ADR 0008 §10): pesan sengaja tanpa rincian agar bukan oracle keberadaan data.
    "tenant.not_selected": {
        "id": ("Tenant belum dipilih", "Pilih tenant terlebih dahulu sebelum mengakses data."),
        "en": ("Tenant not selected", "Select a tenant before accessing this data."),
    },
    "tenant.access_denied": {
        "id": ("Akses ditolak", "Anda tidak memiliki akses ke tenant ini."),
        "en": ("Access denied", "You do not have access to this tenant."),
    },
    "permission.denied": {
        "id": ("Izin tidak cukup", "Anda tidak memiliki izin untuk tindakan ini."),
        "en": ("Permission denied", "You do not have permission to perform this action."),
    },
    "iam.last_owner": {
        "id": ("Owner terakhir", "Tenant harus memiliki minimal satu Owner aktif."),
        "en": ("Last Owner", "The tenant must keep at least one active Owner."),
    },
    "iam.role_name_conflict": {
        "id": (
            "Nama role sudah dipakai",
            "Role lain sudah memakai nama ini. Gunakan nama berbeda.",
        ),
        "en": ("Role name in use", "Another role already uses this name. Use a different name."),
    },
    "iam.invitation_invalid": {
        "id": (
            "Undangan tidak berlaku",
            "Tautan undangan salah, sudah dipakai, dicabut, atau kedaluwarsa. "
            "Minta undangan baru ke admin.",
        ),
        "en": (
            "Invitation not valid",
            "The invitation link is wrong, already used, revoked, or expired. "
            "Ask an administrator for a new one.",
        ),
    },
    "iam.signup_closed": {
        "id": ("Pendaftaran ditutup", "Pendaftaran mandiri sedang ditutup."),
        "en": ("Sign-up closed", "Self-service sign-up is currently closed."),
    },
    "iam.signup_invalid": {
        "id": (
            "Tautan tidak berlaku",
            "Tautan pendaftaran salah, sudah dipakai, atau kedaluwarsa. Minta tautan baru.",
        ),
        "en": (
            "Link not valid",
            "The sign-up link is wrong, already used, or expired. Request a new one.",
        ),
    },
    "iam.signup_account_exists": {
        "id": ("Sudah punya akun", "Email ini sudah punya akun. Masuk dengan akun itu."),
        "en": ("Account already exists", "This email already has an account. Sign in with it."),
    },
    "iam.invitation_email_limit": {
        "id": (
            "Batas email undangan tercapai",
            "Batas harian email undangan sudah tercapai. Kirim undangannya lewat tautan.",
        ),
        "en": (
            "Invitation email limit reached",
            "Today's limit for invitation emails has been reached. Send the invitation as a link.",
        ),
    },
    "iam.invitation_account_exists": {
        "id": (
            "Sudah punya akun",
            "Email ini sudah punya akun. Masuk dengan akun itu, lalu terima undangannya.",
        ),
        "en": (
            "Account already exists",
            "This email already has an account. Sign in with it, then accept the invitation.",
        ),
    },
    "iam.invitation_other_account": {
        "id": (
            "Undangan untuk akun lain",
            "Undangan ini untuk alamat email lain. Masuk dengan akun yang diundang.",
        ),
        "en": (
            "Invitation for another account",
            "This invitation is for a different email address. Sign in with the invited account.",
        ),
    },
    "iam.already_member": {
        "id": (
            "Sudah terdaftar",
            "Email ini sudah menjadi anggota atau sudah punya undangan yang belum diterima.",
        ),
        "en": (
            "Already listed",
            "This email is already a member or already has a pending invitation.",
        ),
    },
    "iam.role_in_use": {
        "id": (
            "Role masih dipakai",
            "Lepaskan role ini dari semua tempat yang memakainya, lalu hapus.",
        ),
        "en": ("Role in use", "Remove this role from everywhere it is used, then delete it."),
    },
    "iam.role_in_use.item.member": {
        "id": ("Anggota", "Masih dipegang anggota, termasuk yang nonaktif atau baru diundang."),
        "en": ("Members", "Still held by members, including inactive or invited ones."),
    },
    "iam.role_in_use.item.approval": {
        "id": (
            "Alur persetujuan",
            "Masih dipakai alur persetujuan atau dokumen yang menunggu persetujuan.",
        ),
        "en": (
            "Approval flows",
            "Still used by an approval flow or a document awaiting approval.",
        ),
    },
    "iam.role_in_use.item.custom_field": {
        "id": ("Field kustom", "Masih membatasi siapa yang melihat atau mengubah field kustom."),
        "en": ("Custom fields", "Still limits who can see or edit a custom field."),
    },
    "company.access_denied": {
        "id": ("Akses company ditolak", "Company tidak valid atau di luar akses Anda."),
        "en": ("Company access denied", "The company is invalid or outside your access."),
    },
    "company.required": {
        "id": ("Company wajib dipilih", "Header X-Company-Id wajib diisi untuk permintaan ini."),
        "en": ("Company required", "The X-Company-Id header is required for this request."),
    },
    "scope.denied": {
        "id": ("Di luar cakupan data", "Data berada di luar cakupan akses Anda."),
        "en": ("Outside data scope", "The data is outside your access scope."),
    },
    "record.posted_locked": {
        "id": (
            "Dokumen sudah diposting",
            "Dokumen yang sudah diposting tidak dapat diubah atau dihapus. "
            "Batalkan atau balik dokumen ini.",
        ),
        "en": (
            "Document already posted",
            "A posted document cannot be changed or deleted. Cancel or reverse it instead.",
        ),
    },
    "recycle.entity_unknown": {
        "id": ("Jenis data tidak dikenal", "Jenis data Recycle Bin yang diminta tidak terdaftar."),
        "en": ("Unknown record type", "The requested Recycle Bin record type is not registered."),
    },
    "recycle.restore_conflict": {
        "id": (
            "Pemulihan bentrok",
            "Data tidak dapat dipulihkan karena kode atau nilai uniknya sudah dipakai data aktif "
            "lain. Ubah atau hapus data yang bentrok, lalu coba pulihkan lagi.",
        ),
        "en": (
            "Restore conflict",
            "The record cannot be restored because its code or unique value is already used by "
            "another active record. Change or delete the conflicting record, then restore again.",
        ),
    },
    "recycle.parent_deleted": {
        "id": (
            "Induk data masih terhapus",
            "Data tidak dapat dipulihkan karena data induknya masih berada di Recycle Bin. "
            "Pulihkan data induk terlebih dahulu.",
        ),
        "en": (
            "Parent record is deleted",
            "The record cannot be restored because its parent is still in the Recycle Bin. "
            "Restore the parent first.",
        ),
    },
    "recycle.purge_exempt": {
        "id": (
            "Dikecualikan dari penghapusan permanen",
            "Data ini wajib disimpan (masa retensi legal) dan tidak dapat dihapus permanen.",
        ),
        "en": (
            "Excluded from permanent deletion",
            "This record must be retained (legal retention) and cannot be permanently deleted.",
        ),
    },
    "recycle.purge_unsupported": {
        "id": (
            "Penghapusan permanen tidak didukung",
            "Jenis data ini tidak mengizinkan penghapusan permanen oleh aplikasi.",
        ),
        "en": (
            "Permanent deletion not supported",
            "This record type does not allow permanent deletion by the application.",
        ),
    },
    "recycle.purge_attachments_unmapped": {
        "id": (
            "Penghapusan permanen ditolak",
            "Data ini memiliki lampiran yang tak bisa dibersihkan otomatis; hubungi administrator.",
        ),
        "en": (
            "Permanent deletion refused",
            "This record has attachments that cannot be cleaned up automatically; "
            "contact an administrator.",
        ),
    },
    "recycle.purge_blocked": {
        "id": (
            "Penghapusan permanen terblokir",
            "Data masih dipakai data lain (termasuk yang ada di Recycle Bin), belum melewati masa "
            "retensi, atau terhapus bersama data induknya.",
        ),
        "en": (
            "Permanent deletion blocked",
            "Other records (including those in the Recycle Bin) still use it, it is still in "
            "retention, or it was deleted together with its parent.",
        ),
    },
    "recycle.purge_blocked.item.used": {
        "id": ("Masih dipakai", "Masih ada data jenis ini yang memakainya."),
        "en": ("Still in use", "Records of this type still use it."),
    },
    "record.in_use": {
        "id": ("Data masih dipakai", "Data tidak dapat dihapus karena masih dipakai data lain."),
        "en": ("Record still in use", "The record cannot be deleted while other records use it."),
    },
    "record.in_use.item.used": {
        "id": ("Masih dipakai", "Masih ada data aktif jenis ini yang memakainya."),
        "en": ("Still in use", "Active records of this type still use it."),
    },
    "plan.limit_exceeded": {
        "id": (
            "Batas paket tercapai",
            "Batas paket tercapai — upgrade paket atau kurangi pemakaian.",
        ),
        "en": ("Plan limit reached", "Plan limit reached — upgrade your plan or reduce usage."),
    },
    "plan.read_only": {
        "id": (
            "Akun baca-saja",
            "Langganan tidak aktif sehingga data hanya dapat dibaca. Upgrade paket untuk menulis.",
        ),
        "en": (
            "Account is read-only",
            "Your subscription is not active, so data is read-only. Upgrade your plan to write.",
        ),
    },
    "module.unknown": {
        "id": ("Modul tidak dikenal", "Modul yang diminta tidak terdaftar."),
        "en": ("Unknown module", "The requested module is not registered."),
    },
    "module.core_immutable": {
        "id": ("Modul inti", "Modul inti selalu aktif dan tidak dapat diubah."),
        "en": ("Core module", "Core modules are always enabled and cannot be changed."),
    },
    "module.dependency_missing": {
        "id": ("Dependensi modul belum aktif", "Aktifkan modul yang dibutuhkan terlebih dahulu."),
        "en": ("Module dependency disabled", "Enable the required modules first."),
    },
    "module.in_use": {
        "id": (
            "Modul masih dipakai",
            "Modul aktif lain bergantung padanya. Nonaktifkan lebih dulu.",
        ),
        "en": ("Module in use", "Another enabled module depends on it. Disable that one first."),
    },
    "module.tenant_required": {
        "id": ("Modul belum aktif di tenant", "Aktifkan modul di level tenant terlebih dahulu."),
        "en": ("Module not enabled for tenant", "Enable the module at tenant level first."),
    },
    "module.disabled": {
        "id": ("Tidak ditemukan", "Fitur ini tidak tersedia."),
        "en": ("Not found", "This feature is not available."),
    },
    "meta.model_unknown": {
        # Sengaja satu pesan untuk key tak dikenal / modul nonaktif / tanpa izin view (anti-oracle).
        "id": ("Tidak ditemukan", "Model yang diminta tidak tersedia."),
        "en": ("Not found", "The requested model is not available."),
    },
    "currency.rate_not_found": {
        "id": (
            "Kurs tidak ditemukan",
            "Belum ada kurs berlaku untuk pasangan mata uang dan tanggal ini.",
        ),
        "en": (
            "Exchange rate not found",
            "No exchange rate is available for this currency pair and date.",
        ),
    },
    "currency.invalid_rate": {
        "id": ("Kurs tidak valid", "Kurs, pasangan mata uang, atau jenis kurs tidak valid."),
        "en": ("Invalid exchange rate", "The rate, currency pair or rate type is invalid."),
    },
    "currency.unknown": {
        "id": ("Mata uang tidak dikenal", "Kode mata uang tidak dikenal atau tidak aktif."),
        "en": ("Unknown currency", "The currency code is unknown or inactive."),
    },
    "numbering.invalid_pattern": {
        "id": ("Pola penomoran tidak valid", "Pola atau tipe dokumen penomoran tidak valid."),
        "en": ("Invalid numbering pattern", "The numbering pattern or document type is invalid."),
    },
    "numbering.series_unavailable": {
        "id": (
            "Seri penomoran tidak tersedia",
            "Belum ada seri penomoran aktif untuk data ini. Isi nomornya sendiri, atau buat seri "
            "di menu Penomoran Dokumen.",
        ),
        "en": (
            "Numbering series unavailable",
            "There is no active numbering series for this record. Enter the number yourself, or "
            "create a series under Document Numbering.",
        ),
    },
    "numbering.series_exhausted": {
        "id": (
            "Nomor seri sudah terpakai",
            "Nomor berikutnya di seri ini sudah dipakai data lain. Ganti awalan pola seri.",
        ),
        "en": (
            "Series numbers already used",
            "The next numbers of this series are used by other records. Change the pattern prefix.",
        ),
    },
    "numbering.context_invalid": {
        "id": (
            "Konteks penomoran tidak valid",
            "Cabang tidak sesuai atau wajib diisi untuk pola ini.",
        ),
        "en": ("Invalid numbering context", "The branch is invalid or required by this pattern."),
    },
    "numbering.series_exists": {
        "id": (
            "Seri sudah ada",
            "Sudah ada seri aktif untuk company, cabang, tipe dokumen, dan perangkat ini.",
        ),
        "en": (
            "Series already exists",
            "An active series for this company, branch, document type and device already exists.",
        ),
    },
    "numbering.pattern_reused": {
        "id": (
            "Pola bisa menghasilkan nomor berulang",
            "Pola ini dapat menghasilkan nomor yang sama dengan seri lain untuk dokumen ini. "
            "Ganti awalan pola.",
        ),
        "en": (
            "Pattern could repeat numbers",
            "This pattern can produce the same numbers as another series for this document. "
            "Change the pattern prefix.",
        ),
    },
    "numbering.series_busy": {
        "id": (
            "Seri sedang dipakai",
            "Seri sedang dipakai untuk menerbitkan nomor. Coba lagi sebentar.",
        ),
        "en": (
            "Series is busy",
            "The series is busy issuing numbers. Please try again shortly.",
        ),
    },
    "numbering.reset_period_locked": {
        "id": (
            "Periode reset terkunci",
            "Periode reset tidak dapat diubah setelah seri menerbitkan nomor.",
        ),
        "en": (
            "Reset period locked",
            "The reset period cannot be changed once the series has issued numbers.",
        ),
    },
    "custom_field.invalid": {
        "id": ("Field kustom tidak valid", "Satu atau lebih field kustom tidak valid."),
        "en": ("Invalid custom fields", "One or more custom fields are invalid."),
    },
    "custom_field.model_invalid": {
        "id": (
            "Model tidak mendukung field kustom",
            "Model yang diminta tidak mendukung field kustom.",
        ),
        "en": (
            "Model does not support custom fields",
            "The requested model does not support custom fields.",
        ),
    },
    "custom_field.definition_invalid": {
        "id": (
            "Definisi field tidak valid",
            "Definisi field kustom tidak valid atau tidak dapat diubah.",
        ),
        "en": (
            "Invalid field definition",
            "The custom field definition is invalid or cannot be changed.",
        ),
    },
    "custom_field.type_mismatch": {
        "id": (
            "Tipe field berbeda",
            "Key field ini sudah dipakai dengan tipe lain pada model yang sama.",
        ),
        "en": (
            "Field type mismatch",
            "This field key is already used with a different type on the same model.",
        ),
    },
    "custom_field.key_reserved": {
        "id": (
            "Key field dicadangkan",
            "Key field ini pernah dipakai dengan tipe lain; gunakan key baru.",
        ),
        "en": (
            "Field key reserved",
            "This field key was used with a different type before; use a new key.",
        ),
    },
    "custom_field.limit_exceeded": {
        "id": (
            "Batas field tercapai",
            "Jumlah definisi field kustom untuk model ini sudah mencapai batas.",
        ),
        "en": (
            "Field limit reached",
            "The number of custom field definitions for this model has reached the limit.",
        ),
    },
    "custom_field.restricted": {
        "id": (
            "Field dibatasi untuk peran lain",
            "Field ini hanya bisa diatur oleh Owner atau pemegang peran yang boleh mengisinya.",
        ),
        "en": (
            "Field limited to other roles",
            "Only the Owner or someone with a role that may fill in this field can manage it.",
        ),
    },
    "custom_field.not_filterable": {
        "id": (
            "Field tidak dapat difilter",
            "Field kustom ini tidak dapat dipakai sebagai filter.",
        ),
        "en": ("Field not filterable", "This custom field cannot be used as a filter."),
    },
    # Pesan per field (`errors[].msg` pada `custom_field.invalid`); tidak pernah memuat nilai input.
    "custom_field.item.required": {
        "id": ("Wajib diisi", "Field ini wajib diisi."),
        "en": ("Required", "This field is required."),
    },
    "custom_field.item.type": {
        "id": ("Tipe tidak sesuai", "Nilai tidak sesuai dengan tipe field."),
        "en": ("Wrong type", "The value does not match the field type."),
    },
    "custom_field.item.min_length": {
        "id": ("Terlalu pendek", "Teks lebih pendek dari batas minimum."),
        "en": ("Too short", "The text is shorter than the minimum length."),
    },
    "custom_field.item.max_length": {
        "id": ("Terlalu panjang", "Teks lebih panjang dari batas maksimum."),
        "en": ("Too long", "The text is longer than the maximum length."),
    },
    "custom_field.item.min": {
        "id": ("Di bawah batas", "Nilai lebih kecil dari batas minimum."),
        "en": ("Below minimum", "The value is smaller than the minimum."),
    },
    "custom_field.item.max": {
        "id": ("Di atas batas", "Nilai lebih besar dari batas maksimum."),
        "en": ("Above maximum", "The value is larger than the maximum."),
    },
    "custom_field.item.scale": {
        "id": ("Desimal berlebih", "Jumlah angka desimal melebihi skala field."),
        "en": ("Too many decimals", "The number of decimals exceeds the field scale."),
    },
    "custom_field.item.choice": {
        "id": ("Pilihan tidak valid", "Nilai bukan salah satu pilihan yang tersedia."),
        "en": ("Invalid choice", "The value is not one of the available options."),
    },
    "custom_field.item.currency": {
        "id": ("Mata uang tidak valid", "Mata uang tidak valid atau tidak sesuai dengan field."),
        "en": ("Invalid currency", "The currency is invalid or does not match the field."),
    },
    "custom_field.item.reference_invalid": {
        "id": ("Referensi tidak valid", "Data yang dirujuk tidak ada atau tidak dapat diakses."),
        "en": ("Invalid reference", "The referenced record does not exist or is not accessible."),
    },
    "custom_field.item.unknown": {
        "id": ("Field tidak dikenal", "Field ini tidak dikenal atau tidak dapat diubah."),
        "en": ("Unknown field", "This field is unknown or cannot be changed."),
    },
    "custom_field.item.too_large": {
        "id": ("Terlalu besar", "Ukuran field kustom melebihi batas."),
        "en": ("Too large", "The custom fields exceed the size limit."),
    },
    "record.approval_pending": {
        "id": (
            "Dokumen menunggu persetujuan",
            "Dokumen yang sedang menunggu persetujuan tidak dapat diubah atau dihapus.",
        ),
        "en": (
            "Document awaiting approval",
            "A document awaiting approval cannot be edited or deleted.",
        ),
    },
    "record.approval_status_protected": {
        "id": (
            "Status persetujuan dilindungi",
            "Status persetujuan hanya dapat diubah oleh alur persetujuan.",
        ),
        "en": (
            "Approval status protected",
            "The approval status can only be changed by the approval workflow.",
        ),
    },
    "approval.no_route": {
        "id": (
            "Tidak ada jalur persetujuan",
            "Alur persetujuan ada tetapi tidak ada jalur yang cocok atau alur tidak aktif. "
            "Hubungi administrator.",
        ),
        "en": (
            "No approval route",
            "An approval flow exists but no route matches or the flow is inactive. "
            "Contact an administrator.",
        ),
    },
    "approval.version_immutable": {
        "id": (
            "Versi alur terkunci",
            "Versi alur persetujuan yang sudah terbit tidak dapat diubah. Buat versi draf baru.",
        ),
        "en": (
            "Flow version locked",
            "A published approval flow version cannot be changed. Create a new draft version.",
        ),
    },
    "approval.stale_level": {
        "id": (
            "Jenjang sudah berubah",
            "Jenjang persetujuan sudah berpindah. Muat ulang dokumen lalu coba lagi.",
        ),
        "en": (
            "Level already changed",
            "The approval level has moved on. Reload the document and try again.",
        ),
    },
    "approval.not_pending": {
        "id": (
            "Persetujuan tidak lagi menunggu",
            "Permintaan persetujuan ini sudah diputuskan atau dibatalkan.",
        ),
        "en": (
            "Approval no longer pending",
            "This approval request has already been decided or cancelled.",
        ),
    },
    "approval.idempotency_mismatch": {
        "id": (
            "Kunci idempotensi bentrok",
            "Kunci idempotensi ini sudah dipakai untuk permintaan yang berbeda.",
        ),
        "en": (
            "Idempotency key conflict",
            "This idempotency key was already used for a different request.",
        ),
    },
    "approval.not_approver": {
        "id": ("Bukan approver", "Anda bukan approver yang berwenang pada jenjang ini."),
        "en": ("Not an approver", "You are not an authorized approver at this level."),
    },
    "approval.self_approval": {
        "id": (
            "Tidak boleh menyetujui sendiri",
            "Pengaju, pembuat, dan pengubah isi dokumen tidak boleh memutuskan persetujuannya, dan "
            "approver tidak boleh bertindak dua kali pada permintaan yang sama.",
        ),
        "en": (
            "Self-approval not allowed",
            "Whoever submitted, created, or changed the document cannot decide its approval, and "
            "an approver cannot act twice on the same request.",
        ),
    },
    "approval.reason_required": {
        "id": (
            "Alasan wajib diisi",
            "Alasan wajib diisi (minimal 3 karakter) untuk menolak atau mengembalikan dokumen.",
        ),
        "en": (
            "Reason required",
            "A reason (at least 3 characters) is required to reject or return a document.",
        ),
    },
    "approval.comment_invalid": {
        "id": ("Komentar tidak valid", "Komentar wajib diisi dan paling banyak 2000 karakter."),
        "en": ("Invalid comment", "The comment is required and must be at most 2000 characters."),
    },
    "approval.approver_type_unavailable": {
        "id": (
            "Tipe approver belum tersedia",
            "Tipe approver jabatan/atasan belum tersedia. Gunakan pengguna atau role.",
        ),
        "en": (
            "Approver type unavailable",
            "Position/supervisor approvers are not available yet. Use a user or a role.",
        ),
    },
    "approval.flow_exists": {
        "id": (
            "Alur sudah ada",
            "Jenis dokumen ini sudah punya alur persetujuan. Buka alur itu lalu buat versi baru.",
        ),
        "en": (
            "Flow already exists",
            "This document type already has an approval flow. Open that flow and create a new "
            "version.",
        ),
    },
    "approval.position_taken": {
        "id": (
            "Urutan sudah dipakai",
            "Prioritas atau urutan ini sudah dipakai di versi yang sama. Pakai angka lain.",
        ),
        "en": (
            "Position already used",
            "This priority or order is already used in the same version. Use another number.",
        ),
    },
    "approval.flow_invalid": {
        "id": (
            "Alur persetujuan tidak valid",
            "Definisi alur persetujuan tidak lengkap atau tidak konsisten.",
        ),
        "en": (
            "Invalid approval flow",
            "The approval flow definition is incomplete or inconsistent.",
        ),
    },
    "approval.condition_invalid": {
        "id": (
            "Kondisi cabang tidak valid",
            "Kondisi cabang memakai field, operator, atau nilai yang tidak diizinkan.",
        ),
        "en": (
            "Invalid branch condition",
            "The branch condition uses a field, operator or value that is not allowed.",
        ),
    },
    "approval.condition_restricted": {
        "id": (
            "Field dibatasi untuk peran lain",
            "Syarat memakai field kustom yang tidak boleh Anda lihat. Hanya Owner atau pemegang "
            "peran yang boleh melihat field itu yang bisa membuat syarat ini.",
        ),
        "en": (
            "Field limited to other roles",
            "The condition uses a custom field you may not see. Only the Owner or someone with a "
            "role that may see it can create this condition.",
        ),
    },
    "approval.document_type_unknown": {
        "id": (
            "Jenis dokumen tidak dikenal",
            "Jenis dokumen ini belum terdaftar untuk persetujuan.",
        ),
        "en": ("Unknown document type", "This document type is not registered for approval."),
    },
    "approval.not_submittable": {
        "id": (
            "Dokumen tidak dapat diajukan",
            "Hanya dokumen berstatus draf atau dikembalikan yang dapat diajukan.",
        ),
        "en": (
            "Document cannot be submitted",
            "Only draft or returned documents can be submitted.",
        ),
    },
}


class ProblemError(Exception):
    """Dasar error API yang dirender sebagai Problem Details (kode harus ada di `_MESSAGES`)."""

    code: str = "error"
    status_code: int = 500
    # Detik sampai boleh mencoba lagi → header `Retry-After` (429).
    retry_after: int | None = None
    # Temuan per item (mis. per field): `[{"loc": [...], "code": ...}]`; `msg` dirender dari
    # `_MESSAGES["<code>.item.<item code>"]` menurut bahasa permintaan (tanpa nilai input).
    errors: tuple[dict[str, Any], ...] | None = None
    item_message_prefix: str = ""
    # Parameter penyebab (mis. `("query", "sort")`) → `errors[].loc` di respons; opsional.
    loc: tuple[str, ...] | None = None
    # Data terstruktur untuk klien → `details` (hanya nilai milik tenant sendiri, tanpa rahasia).
    # Set per instance (`self.details = {...}`); jangan diisi/dimutasi di level class, karena dict
    # class dipakai bersama semua request (bisa bocor antar-tenant).
    details: dict[str, object] | None = None


class RecordError(ProblemError):
    code: str = "record.error"
    status_code: int = 500


class RecordNotFound(RecordError):
    """Record tidak ada, sudah dihapus, atau milik tenant lain (sengaja tak dibedakan → 404)."""

    code = "record.not_found"
    status_code = 404


class VersionConflict(RecordError):
    """`expected_version` (If-Match) tidak cocok, atau record berubah bersamaan saat flush."""

    code = "record.version_conflict"
    status_code = 409


class RecordConflict(RecordError):
    """`id` record baru sudah dipakai — oleh tenant sendiri **atau** tenant lain (PK global).

    Kedua kasus sengaja identik (kode, status, pesan) agar keberadaan baris tenant lain tidak
    bocor. Klien sinkron: `GET` id tersebut; 200 = sudah tersimpan (retry), 404 = buat id baru.
    """

    code = "record.conflict"
    status_code = 409


class RecordReferenceInvalid(RecordError):
    """FK (sqlstate 23503) dari input klien: target tak ada **atau** milik tenant lain.

    Kedua kasus identik (kode, status, pesan) agar FK tidak menjadi oracle keberadaan.
    """

    code = "record.reference_invalid"
    status_code = 422


class InvalidInput(RecordError):
    """Input tak valid yang baru terdeteksi di lapis service/controller (422 `request.invalid`)."""

    code = "request.invalid"
    status_code = 422


class ExportTooManyRows(RecordError):
    """Hasil ekspor melebihi batas baris (422); pengguna menyaring data, bukan menerima potongan."""

    code = "export.too_many_rows"
    status_code = 422


class ExportBusy(RecordError):
    """Pengguna ini masih menunggu ekspornya, atau proses server sudah penuh ekspor (429)."""

    code = "export.busy"
    status_code = 429
    retry_after = 10


class ExportRateLimited(RecordError):
    """Terlalu banyak berkas ekspor diminta pengguna ini dalam semenit terakhir (429)."""

    code = "export.rate_limited"
    status_code = 429
    retry_after = 60


class ImportBusy(RecordError):
    """Slot berkas (ekspor/impor) pengguna, tenant, atau proses ini sedang penuh (429)."""

    code = "import.busy"
    status_code = 429
    retry_after = 10


class ImportRateLimited(RecordError):
    """Terlalu banyak berkas impor dikirim pengguna ini dalam semenit terakhir (429)."""

    code = "import.rate_limited"
    status_code = 429
    retry_after = 60


class ListFieldNotAllowed(RecordError):
    """Field query list (sort/filter/group_by) tak dikenal, tak terekspos, atau tak ber-flag.

    Semua alasan sengaja identik (kode, status, pesan); hanya `loc` (nama param) yang berbeda.
    """

    code = "list.field_not_allowed"
    status_code = 422

    def __init__(self, *loc: str) -> None:
        super().__init__(self.code)
        self.loc = ("query", *loc)


class InvalidListParam(InvalidInput):
    """Nilai param list (sort/filter/group_by) salah bentuk/tipe (422 `request.invalid`)."""

    def __init__(self, *loc: str) -> None:
        super().__init__("invalid list parameter")
        self.loc = ("query", *loc)


class PreconditionRequired(RecordError):
    """Update tanpa `If-Match` (versi) yang valid; optimistic locking wajib (ADR 0004)."""

    code = "record.precondition_required"
    status_code = 428


class CodeConflict(RecordError):
    """Kode unik (per tenant / company) sudah dipakai record aktif lain."""

    code = "org.code_conflict"
    status_code = 409


class RecordFieldInvalid(RecordError):
    """Aturan modul menolak satu isian. `reason` = kunci `_MESSAGES`; pesannya tampil di field itu
    di form, dan di kolom itu pada hasil impor. Pesan tidak memuat nilai yang dikirim."""

    code = "record.field_invalid"
    status_code = 422

    def __init__(self, field: str, reason: str) -> None:
        super().__init__(f"{field}: {reason}")
        self.field, self.reason = field, reason
        self.errors = ({"loc": ("body", field), "code": reason},)


class LineIssue(NamedTuple):
    """Satu galat baris. `row` = indeks di array yang dikirim; None = seluruh tabel."""

    code: str  # kunci `_MESSAGES`
    row: int | None = None
    field: str | None = None


class RecordLinesInvalid(RecordError):
    """Galat per baris (ADR 0024 §3), bentuknya sama dengan galat Pydantic: `loc` = `body`, `lines`,
    indeks, kolom. Paling banyak `MAX_VALIDATION_ERRORS`, tanpa memuat nilai yang dikirim."""

    code = "record.field_invalid"
    status_code = 422

    def __init__(self, issues: Sequence[LineIssue]) -> None:
        super().__init__(self.code)
        self.issues = tuple(issues[:MAX_VALIDATION_ERRORS])
        self.errors = tuple(
            {
                "loc": ("body", "lines")
                + (() if i.row is None else (str(i.row),))
                + (() if i.field is None else (i.field,)),
                "code": i.code,
            }
            for i in self.issues
        )


class AccountsAlreadyExist(RecordError):
    """Template bagan akun hanya untuk perusahaan yang belum punya akun aktif."""

    code = "accounting.accounts_exist"
    status_code = 409


class PeriodLocked(RecordError):
    """Tanggal transaksi ada di periode akuntansi yang sudah ditutup (ACC-04)."""

    code = "accounting.period_locked"
    status_code = 409

    def __init__(self, locked_until: date) -> None:
        super().__init__()
        self.details = {"locked_until": locked_until.isoformat()}


class AccountRoleUnmapped(RecordError):
    """Peran akun yang diminta posting belum dipetakan di perusahaan ini (ACC-03)."""

    code = "accounting.role_unmapped"
    status_code = 422

    def __init__(self, role: str) -> None:
        super().__init__(role)
        self.details = {"role": role}


class JournalSourcePosted(RecordError):
    """Kejadian dokumen asal ini sudah punya jurnal."""

    code = "accounting.source_posted"
    status_code = 409


class JournalAlreadyReversed(RecordError):
    code = "accounting.already_reversed"
    status_code = 409


class RecordInUse(RecordError):
    """Record tidak boleh dihapus selama masih dirujuk data aktif; `errors[].loc` berakhir dengan
    jenis datanya (nama tabel, sama dengan jenis di log audit dan Recycle Bin)."""

    code = "record.in_use"
    status_code = 409
    item_message_prefix = "record.in_use.item."

    def __init__(self, used_by: Iterable[str]) -> None:
        super().__init__(self.code)
        self.errors = tuple({"loc": ("used_by", kind), "code": "used"} for kind in used_by)


class ImxError(ProblemError):
    """Penolakan berkas impor/ekspor (CORE-IMX); `code` stabil `imx.*` diberikan saat konstruksi."""

    status_code = 422

    def __init__(self, code: str, status_code: int = 422) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


class PlanLimitExceeded(RecordError):
    """Penambahan melampaui batas paket (ADR 0020 §6); 409 karena bergantung keadaan tenant."""

    code = "plan.limit_exceeded"
    status_code = 409

    def __init__(self, key: str, *, limit: int, current: int, module: str | None = None) -> None:
        super().__init__(self.code)
        self.details = {"key": key, "limit": limit, "current": current}
        if module is not None:
            self.details["module"] = module


class PlanReadOnly(RecordError):
    """Hak tulis tenant dicabut (`read_only`/`archived`/fail-closed, ADR 0020 §6)."""

    code = "plan.read_only"
    status_code = 403


class RecordPostedLocked(RecordError):
    """Record bertanda terposting (`__posted_statuses__`) tidak boleh diubah atau dihapus
    (PRD §7.7 REC-06)."""

    code = "record.posted_locked"
    status_code = 422


class RecordApprovalPending(RecordError):
    """Dokumen `pending` approval terkunci (APV-05): 409 karena sementara, bukan permanen."""

    code = "record.approval_pending"
    status_code = 409


class ApprovalStatusProtected(RecordError):
    """`approval_status` hanya boleh diubah engine approval (bukan lewat repository/ORM biasa)."""

    code = "record.approval_status_protected"
    status_code = 422


class RecycleEntityUnknown(RecordError):
    code = "recycle.entity_unknown"
    status_code = 404


class RestoreConflict(RecordError):
    """Restore melanggar unique parsial (kode dipakai record aktif baru); data tidak berubah."""

    code = "recycle.restore_conflict"
    status_code = 409

    def __init__(self, constraint: str | None = None) -> None:
        super().__init__(constraint or "")
        self.constraint = constraint  # hanya untuk log/test, tidak masuk respons


class RestoreParentDeleted(RecordError):
    """Restore anak ditolak selama induknya masih terhapus."""

    code = "recycle.parent_deleted"
    status_code = 409


class PurgeExempt(RecordError):
    """Model dikecualikan dari purge (retensi legal)."""

    code = "recycle.purge_exempt"
    status_code = 422


class PurgeUnsupported(RecordError):
    """Role aplikasi tak punya hak DELETE pada tabel ini."""

    code = "recycle.purge_unsupported"
    status_code = 422


class PurgeAttachmentsUnmapped(RecordError):
    """Record punya lampiran tetapi model belum memetakan `__attachment_parent__` (fail-closed)."""

    code = "recycle.purge_attachments_unmapped"
    status_code = 422


class PurgeBlocked(RecordError):
    """Purge terhalang rujukan / anak yang belum melewati retensi; `errors[].loc` berakhir dengan
    jenis data yang menahan bila diketahui (seperti `RecordInUse`)."""

    code = "recycle.purge_blocked"
    status_code = 409
    item_message_prefix = "recycle.purge_blocked.item."

    def __init__(self, used_by: Iterable[str] = ()) -> None:
        super().__init__(self.code)
        self.errors = tuple({"loc": ("used_by", kind), "code": "used"} for kind in used_by)


class AccessError(ProblemError):
    """Penolakan otorisasi (ADR 0008 §10)."""


class TenantNotSelected(AccessError):
    code = "tenant.not_selected"
    status_code = 403


class TenantAccessDenied(AccessError):
    """Bukan member aktif / member terhapus / tenant nonaktif (pesan identik)."""

    code = "tenant.access_denied"
    status_code = 403


class PermissionDenied(AccessError):
    code = "permission.denied"
    status_code = 403


class LastOwnerRequired(ProblemError):
    """Perubahan akan membuat tenant tanpa Owner aktif (ADR 0008 §9)."""

    code = "iam.last_owner"
    status_code = 409


class SignupClosed(ProblemError):
    code = "iam.signup_closed"
    status_code = 403


class SignupInvalid(ProblemError):
    """Tautan pendaftaran salah, terpakai, diganti, atau kedaluwarsa (identik)."""

    code = "iam.signup_invalid"
    status_code = 400


class SignupAccountExists(ProblemError):
    code = "iam.signup_account_exists"
    status_code = 409


class InvitationInvalid(ProblemError):
    """Token undangan salah/terpakai/dicabut/kedaluwarsa, atau tenant nonaktif (identik)."""

    code = "iam.invitation_invalid"
    status_code = 400


class InvitationEmailLimit(ProblemError):
    """Jatah harian email undangan semua tenant Trial habis; undangan tanpa email tetap bisa."""

    code = "iam.invitation_email_limit"
    status_code = 429
    retry_after = 3600


class InvitationAccountExists(ProblemError):
    code = "iam.invitation_account_exists"
    status_code = 409


class InvitationOtherAccount(ProblemError):
    code = "iam.invitation_other_account"
    status_code = 403


class AlreadyMember(ProblemError):
    code = "iam.already_member"
    status_code = 409


class RoleNameConflict(ProblemError):
    """Nama role (tanpa beda huruf besar/kecil) sudah dipakai role aktif lain di tenant ini."""

    code = "iam.role_name_conflict"
    status_code = 409


class RoleInUse(ProblemError):
    """Role masih dirujuk; `errors[].code` = tempat pemakaiannya (`iam.role_usage`)."""

    code = "iam.role_in_use"
    status_code = 409
    item_message_prefix = "iam.role_in_use.item."

    def __init__(self, used_by: Iterable[str]) -> None:
        super().__init__(self.code)
        self.errors = tuple({"loc": ("path", "role_id"), "code": kind} for kind in used_by)


class CompanyAccessDenied(AccessError):
    """`X-Company-Id` salah format / tak ada / terhapus / di luar scope (identik)."""

    code = "company.access_denied"
    status_code = 403


class CompanyRequired(AccessError):
    code = "company.required"
    status_code = 400


class ScopeDenied(AccessError):
    """Tulis ke company/cabang/gudang di luar scope user (identik untuk id ada/tidak ada)."""

    code = "scope.denied"
    status_code = 403


def preferred_language(accept_language: str | None) -> str:
    """Pilih `id`/`en` dari header Accept-Language (menghormati bobot q)."""
    candidates: list[tuple[float, int, str]] = []
    for position, part in enumerate((accept_language or "").split(",")):
        tag, _, params = part.strip().partition(";")
        lang = tag.strip().lower().split("-")[0]
        q = 1.0
        params = params.strip().replace(" ", "")
        if params.startswith("q="):
            try:
                q = float(params[2:])
            except ValueError:
                continue
        if lang in _SUPPORTED_LANGUAGES and q > 0:
            candidates.append((q, -position, lang))
    return max(candidates)[2] if candidates else DEFAULT_LANGUAGE


def error_message(code: str, lang: str) -> str:
    """Pesan rinci untuk `code` (untuk laporan yang memuat banyak galat, mis. impor)."""
    return _MESSAGES[code][lang][1]


def problem_response(exc: ProblemError, request: Request) -> JSONResponse:
    lang = preferred_language(request.headers.get("accept-language"))
    title, detail = _MESSAGES[exc.code][lang]
    headers = {"Content-Language": lang}
    if exc.retry_after is not None:
        headers["Retry-After"] = str(max(1, exc.retry_after))
    if exc.status_code == 401:
        headers["WWW-Authenticate"] = "Bearer"
    content: dict[str, Any] = {
        "type": "about:blank",
        "title": title,
        "status": exc.status_code,
        "detail": detail,
        "code": exc.code,
    }
    if exc.details is not None:
        content["details"] = exc.details
    if exc.errors is not None:
        content["errors"] = [
            {
                "loc": list(item["loc"]),
                "code": item["code"],
                "msg": _MESSAGES[f"{exc.item_message_prefix}{item['code']}"][lang][1],
            }
            for item in exc.errors
        ]
    elif exc.loc is not None:
        content["errors"] = [{"type": exc.code, "loc": list(exc.loc), "msg": title}]
    return JSONResponse(
        status_code=exc.status_code, content=content, media_type=PROBLEM_JSON, headers=headers
    )


async def _record_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProblemError)
    return problem_response(exc, request)


MAX_VALIDATION_ERRORS = 50
MAX_LOC_CHARS = 100  # nama field asing (kunci JSON dari klien) ikut dipantulkan di `loc`


def _limit_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Maksimal `MAX_VALIDATION_ERRORS` entri (#257). Galat pertama tiap field didahulukan, supaya
    satu daftar panjang yang salah tidak menyembunyikan galat field lain di form."""
    if len(errors) <= MAX_VALIDATION_ERRORS:
        return errors
    first: dict[tuple[str, ...], int] = {}
    for i, error in enumerate(errors):
        first.setdefault(tuple(error["loc"][:2]), i)  # ("body", <field>)
    rest = sorted(set(range(len(errors))) - set(first.values()))
    keep = [*first.values(), *rest][:MAX_VALIDATION_ERRORS]
    return [errors[i] for i in sorted(keep)]


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """422 tanpa `input`/`ctx` Pydantic: isi body (password, token) tidak pernah dipantulkan."""
    assert isinstance(exc, RequestValidationError)
    lang = preferred_language(request.headers.get("accept-language"))
    title, detail = _MESSAGES["request.invalid"][lang]
    errors = [
        {
            "type": str(e.get("type", "")),
            "loc": [str(x)[:MAX_LOC_CHARS] for x in e.get("loc", ())],
            "msg": e.get("msg"),
        }
        for e in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={
            "type": "about:blank",
            "title": title,
            "status": 422,
            "detail": detail,
            "code": "request.invalid",
            "errors": _limit_errors(errors),
        },
        media_type=PROBLEM_JSON,
        headers={"Content-Language": lang},
    )


class StorageUrlInvalid(ProblemError):
    """URL storage bertanda tangan tak sah (rute dev `/_local-storage`, #161)."""

    code = "storage.url_invalid"
    status_code = 403


class RequestBodyTooLarge(ProblemError):
    """Body melewati batas rute (`framework.body_limit`), ditolak sebelum di-parse."""

    code = "request.body_too_large"
    status_code = 413


class StorageBodyTooLarge(ProblemError):
    code = "storage.body_too_large"
    status_code = 413


class CryptoUnavailable(ProblemError):
    """Kunci enkripsi field tidak dikonfigurasi/tidak valid (gagal tertutup, tanpa rincian)."""

    code = "security.crypto_unavailable"
    status_code = 503


async def _crypto_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    return problem_response(CryptoUnavailable(CryptoUnavailable.code), request)


TRANSIENT_LOCK_SQLSTATES = frozenset({"40P01", "55P03"})  # deadlock_detected, lock_not_available


async def _lock_conflict_handler(request: Request, exc: Exception) -> JSONResponse:
    """Deadlock/lock timeout (mis. guard IAM) → 409 yang dapat diulang, bukan 500."""
    assert isinstance(exc, DBAPIError)
    if getattr(exc.orig, "sqlstate", None) in TRANSIENT_LOCK_SQLSTATES:
        return problem_response(VersionConflict(VersionConflict.code), request)
    raise exc


def register_record_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DBAPIError, _lock_conflict_handler)
    app.add_exception_handler(FieldCryptoUnavailable, _crypto_unavailable_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(RecordNotFound, _record_error_handler)
    app.add_exception_handler(VersionConflict, _record_error_handler)
    app.add_exception_handler(RecordConflict, _record_error_handler)
    app.add_exception_handler(RecordReferenceInvalid, _record_error_handler)
    app.add_exception_handler(CodeConflict, _record_error_handler)
    app.add_exception_handler(RecordInUse, _record_error_handler)
    app.add_exception_handler(ProblemError, _record_error_handler)
