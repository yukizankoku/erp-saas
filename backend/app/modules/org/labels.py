"""Nama kolom dan baris contoh untuk impor/ekspor daftar org (CORE-IMX)."""

from collections.abc import Mapping

from app.framework.resource_registry import FieldLabels

# Harus sama dengan `field.<model>.<field>` di packages/i18n (dijaga test).
FIELD_LABELS: Mapping[str, FieldLabels] = {
    "org.company": {
        "code": ("Kode", "Code"),
        "legal_name": ("Nama badan hukum", "Legal name"),
        "npwp": ("NPWP", "Tax ID (NPWP)"),
        "address": ("Alamat", "Address"),
        "functional_currency": ("Mata uang fungsional", "Functional currency"),
        "timezone": ("Zona waktu", "Time zone"),
        "default_language": ("Bahasa default", "Default language"),
        "fiscal_year_start_month": ("Bulan awal tahun fiskal", "Fiscal year start month"),
        "created_at": ("Dibuat", "Created"),
        "updated_at": ("Diubah", "Updated"),
    },
    "org.branch": {
        "company_id": ("Perusahaan", "Company"),
        "code": ("Kode", "Code"),
        "name": ("Nama", "Name"),
        "address": ("Alamat", "Address"),
        "timezone": ("Zona waktu", "Time zone"),
        "created_at": ("Dibuat", "Created"),
        "updated_at": ("Diubah", "Updated"),
    },
    "org.warehouse": {
        "company_id": ("Perusahaan", "Company"),
        "branch_id": ("Cabang", "Branch"),
        "code": ("Kode", "Code"),
        "name": ("Nama", "Name"),
        "created_at": ("Dibuat", "Created"),
        "updated_at": ("Diubah", "Updated"),
    },
}

EXAMPLES: Mapping[str, Mapping[str, str]] = {
    "org.company": {
        "code": "CTH",
        "legal_name": "PT Contoh Sejahtera",
        "functional_currency": "IDR",
        "timezone": "Asia/Jakarta",
        "default_language": "id",
        "fiscal_year_start_month": "1",
    },
    "org.branch": {"code": "CTH-01", "name": "Cabang Contoh", "timezone": "Asia/Jakarta"},
    "org.warehouse": {"code": "CTH-G1", "name": "Gudang Contoh"},
}
