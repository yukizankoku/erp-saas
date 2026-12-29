# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="contacts",
    name="module.contacts",
    version="1.0.0",
    icon="users",
    permissions="app.modules.contacts.generated.permissions",
    depends_on=(
        "approval",
        "numbering",
        "org",
    ),
    menu=(
        MenuItem(
            key="contacts",
            label="menu.contacts",
            order=100,
            children=(
                MenuItem(
                    key="contacts.category",
                    label="menu.contacts.category",
                    order=10,
                    route="/contacts/categories",
                    permission="contacts.category.view",
                    model="contacts.category",
                ),
                MenuItem(
                    key="contacts.contact",
                    label="menu.contacts.contact",
                    order=20,
                    route="/contacts/contacts",
                    permission="contacts.contact.view",
                    model="contacts.contact",
                ),
            ),
        ),
    ),
)
