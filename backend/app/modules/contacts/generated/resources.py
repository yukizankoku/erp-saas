# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.framework.custom_fields.registry import customizable
from app.framework.resource_registry import Resource, resources
from app.modules.contacts.category_service import CategoryService
from app.modules.contacts.contact_service import ContactService

resources.register(
    Resource(
        "contacts.category",
        CategoryService,
        {
            "code": ("Kode", "Code"),
            "name": ("Nama", "Name"),
            "description": ("Keterangan", "Description"),
            "created_at": ("Dibuat", "Created"),
            "updated_at": ("Diubah", "Updated"),
        },
        {"code": "CTH", "name": "Contoh Nama", "description": "Contoh Keterangan"},
    )
)
customizable.register(
    "contacts.category", CategoryService.repository.model, CategoryService.repository
)

resources.register(
    Resource(
        "contacts.contact",
        ContactService,
        {
            "company_id": ("Perusahaan", "Company"),
            "code": ("Kode", "Code"),
            "name": ("Nama", "Name"),
            "kind": ("Jenis", "Kind"),
            "category_id": ("Kategori", "Category"),
            "branch_id": ("Cabang", "Branch"),
            "email": ("Email", "Email"),
            "phone": ("Telepon", "Phone"),
            "address": ("Alamat", "Address"),
            "credit_limit": ("Batas kredit", "Credit limit"),
            "payment_days": ("Tempo bayar (hari)", "Payment term (days)"),
            "discount": ("Diskon (%)", "Discount (%)"),
            "since": ("Bekerja sama sejak", "Partner since"),
            "is_taxable": ("Pengusaha Kena Pajak (PKP)", "VAT registered"),
            "notes": ("Catatan", "Notes"),
            "approval_status": ("Status persetujuan", "Approval status"),
            "created_at": ("Dibuat", "Created"),
            "updated_at": ("Diubah", "Updated"),
        },
        {
            "code": "CTH",
            "name": "Contoh Nama",
            "kind": "customer",
            "email": "Contoh Email",
            "phone": "Contoh Telepon",
            "address": "Contoh Alamat",
            "credit_limit": "10000",
            "payment_days": "1",
            "discount": "1",
            "since": "2026-12-31",
            "notes": "Contoh Catatan",
        },
    )
)
customizable.register(
    "contacts.contact", ContactService.repository.model, ContactService.repository
)
