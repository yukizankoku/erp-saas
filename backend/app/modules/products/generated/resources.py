# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.framework.custom_fields.registry import customizable
from app.framework.resource_registry import Resource, resources
from app.modules.products.category_service import CategoryService
from app.modules.products.product_service import ProductService
from app.modules.products.product_unit_service import ProductUnitService
from app.modules.products.unit_service import UnitService

resources.register(
    Resource(
        "products.product",
        ProductService,
        {
            "company_id": ("Perusahaan", "Company"),
            "code": ("Kode", "Code"),
            "name": ("Nama", "Name"),
            "kind": ("Jenis", "Kind"),
            "unit_id": ("Satuan", "Unit"),
            "category_id": ("Kategori", "Category"),
            "barcode": ("Barcode", "Barcode"),
            "sale_price": ("Harga jual", "Sale price"),
            "is_discontinued": ("Tidak dijual lagi", "Discontinued"),
            "description": ("Keterangan", "Description"),
            "created_at": ("Dibuat", "Created"),
            "updated_at": ("Diubah", "Updated"),
        },
        {
            "code": "CTH",
            "name": "Contoh Nama",
            "kind": "stock",
            "barcode": "Contoh Barcode",
            "sale_price": "10000",
            "description": "Contoh Keterangan",
        },
    )
)
customizable.register(
    "products.product", ProductService.repository.model, ProductService.repository
)

resources.register(
    Resource(
        "products.category",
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
    "products.category", CategoryService.repository.model, CategoryService.repository
)

resources.register(
    Resource(
        "products.unit",
        UnitService,
        {
            "code": ("Kode", "Code"),
            "name": ("Nama", "Name"),
            "base_unit_id": ("Satuan dasar", "Base unit"),
            "factor": ("Isi dalam satuan dasar", "Quantity in base unit"),
            "created_at": ("Dibuat", "Created"),
            "updated_at": ("Diubah", "Updated"),
        },
        {"code": "CTH", "name": "Contoh Nama"},
    )
)
customizable.register("products.unit", UnitService.repository.model, UnitService.repository)

resources.register(
    Resource(
        "products.product_unit",
        ProductUnitService,
        {
            "company_id": ("Perusahaan", "Company"),
            "code": ("Kode", "Code"),
            "name": ("Nama", "Name"),
            "product_id": ("Produk", "Product"),
            "unit_id": ("Satuan", "Unit"),
            "factor": ("Isi dalam satuan dasar", "Quantity in base unit"),
            "barcode": ("Barcode", "Barcode"),
            "created_at": ("Dibuat", "Created"),
            "updated_at": ("Diubah", "Updated"),
        },
        {"code": "CTH", "name": "Contoh Nama", "factor": "1", "barcode": "Contoh Barcode"},
    )
)
customizable.register(
    "products.product_unit", ProductUnitService.repository.model, ProductUnitService.repository
)
