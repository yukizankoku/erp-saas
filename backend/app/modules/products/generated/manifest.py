# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="products",
    name="module.products",
    version="1.0.0",
    icon="box",
    permissions="app.modules.products.generated.permissions",
    depends_on=(
        "numbering",
        "org",
    ),
    menu=(
        MenuItem(
            key="products",
            label="menu.products",
            order=90,
            children=(
                MenuItem(
                    key="products.product",
                    label="menu.products.product",
                    order=10,
                    route="/products/products",
                    permission="products.product.view",
                    model="products.product",
                ),
                MenuItem(
                    key="products.category",
                    label="menu.products.category",
                    order=20,
                    route="/products/categories",
                    permission="products.category.view",
                    model="products.category",
                ),
                MenuItem(
                    key="products.unit",
                    label="menu.products.unit",
                    order=30,
                    route="/products/units",
                    permission="products.unit.view",
                    model="products.unit",
                ),
            ),
        ),
    ),
)
