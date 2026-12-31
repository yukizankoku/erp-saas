# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.framework.custom_fields.registry import customizable
from app.framework.resource_registry import Resource, resources
from app.modules.contacts.address_service import AddressService
from app.modules.contacts.category_service import CategoryService
from app.modules.contacts.contact_service import ContactService
from app.modules.contacts.payment_term_service import PaymentTermService
from app.modules.contacts.person_service import PersonService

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
            "address": ("Alamat utama", "Main address"),
            "credit_limit": ("Batas kredit", "Credit limit"),
            "payment_term_id": ("Termin pembayaran", "Payment term"),
            "payment_days": ("Tempo bayar lama (hari)", "Old payment term (days)"),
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
            "address": "Contoh Alamat utama",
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

resources.register(
    Resource(
        "contacts.address",
        AddressService,
        {
            "company_id": ("Perusahaan", "Company"),
            "code": ("Kode", "Code"),
            "name": ("Nama alamat", "Address name"),
            "contact_id": ("Kontak", "Contact"),
            "kind": ("Jenis", "Kind"),
            "line": ("Alamat", "Address"),
            "city": ("Kota", "City"),
            "postal_code": ("Kode pos", "Postal code"),
            "phone": ("Telepon", "Phone"),
            "is_default": ("Alamat bawaan", "Default address"),
            "branch_id": ("Cabang", "Branch"),
            "created_at": ("Dibuat", "Created"),
            "updated_at": ("Diubah", "Updated"),
        },
        {
            "code": "CTH",
            "name": "Contoh Nama alamat",
            "kind": "billing",
            "line": "Contoh Alamat",
            "city": "Contoh Kota",
            "postal_code": "Contoh Kode ",
            "phone": "Contoh Telepon",
        },
    )
)
customizable.register(
    "contacts.address", AddressService.repository.model, AddressService.repository
)

resources.register(
    Resource(
        "contacts.person",
        PersonService,
        {
            "company_id": ("Perusahaan", "Company"),
            "code": ("Kode", "Code"),
            "name": ("Nama", "Name"),
            "contact_id": ("Kontak", "Contact"),
            "position": ("Jabatan", "Position"),
            "email": ("Email", "Email"),
            "phone": ("Telepon", "Phone"),
            "notes": ("Catatan", "Notes"),
            "branch_id": ("Cabang", "Branch"),
            "created_at": ("Dibuat", "Created"),
            "updated_at": ("Diubah", "Updated"),
        },
        {
            "code": "CTH",
            "name": "Contoh Nama",
            "position": "Contoh Jabatan",
            "email": "Contoh Email",
            "phone": "Contoh Telepon",
            "notes": "Contoh Catatan",
        },
    )
)
customizable.register("contacts.person", PersonService.repository.model, PersonService.repository)

resources.register(
    Resource(
        "contacts.payment_term",
        PaymentTermService,
        {
            "code": ("Kode", "Code"),
            "name": ("Nama", "Name"),
            "days": ("Hari", "Days"),
            "description": ("Keterangan", "Description"),
            "created_at": ("Dibuat", "Created"),
            "updated_at": ("Diubah", "Updated"),
        },
        {"code": "CTH", "name": "Contoh Nama", "days": "1", "description": "Contoh Keterangan"},
    )
)
customizable.register(
    "contacts.payment_term", PaymentTermService.repository.model, PaymentTermService.repository
)
