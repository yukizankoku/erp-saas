# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.framework.custom_fields.registry import customizable
from app.framework.resource_registry import Resource, resources
from app.modules.accounting.account_service import AccountService

resources.register(
    Resource(
        "accounting.account",
        AccountService,
        {
            "company_id": ("Perusahaan", "Company"),
            "code": ("Kode", "Code"),
            "name": ("Nama", "Name"),
            "account_type": ("Jenis", "Type"),
            "parent_id": ("Akun induk", "Parent account"),
            "is_group": ("Akun kelompok", "Group account"),
            "is_inactive": ("Tidak dipakai lagi", "Inactive"),
            "description": ("Keterangan", "Description"),
            "created_at": ("Dibuat", "Created"),
            "updated_at": ("Diubah", "Updated"),
        },
        {
            "code": "CTH",
            "name": "Contoh Nama",
            "account_type": "cash_bank",
            "description": "Contoh Keterangan",
        },
    )
)
customizable.register(
    "accounting.account", AccountService.repository.model, AccountService.repository
)
