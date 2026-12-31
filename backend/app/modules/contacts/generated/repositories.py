# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.framework.resource import ResourceRepository
from app.modules.contacts.generated.models import Address, Category, Contact, PaymentTerm, Person


class CategoryRepository(ResourceRepository[Category]):
    model = Category


class ContactRepository(ResourceRepository[Contact]):
    model = Contact


class AddressRepository(ResourceRepository[Address]):
    model = Address


class PersonRepository(ResourceRepository[Person]):
    model = Person


class PaymentTermRepository(ResourceRepository[PaymentTerm]):
    model = PaymentTerm
