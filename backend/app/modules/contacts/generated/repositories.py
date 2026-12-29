# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.framework.resource import ResourceRepository
from app.modules.contacts.generated.models import Category, Contact


class CategoryRepository(ResourceRepository[Category]):
    model = Category


class ContactRepository(ResourceRepository[Contact]):
    model = Contact
