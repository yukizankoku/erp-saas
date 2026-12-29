"""Aturan bisnis contacts.contact. Berkas ini milik Anda: generator tidak menimpanya."""

from app.framework.resource import ResourceService
from app.modules.contacts.generated.models import Contact
from app.modules.contacts.generated.repositories import ContactRepository
from app.modules.contacts.generated.schemas import ContactCreate, ContactUpdate


class ContactService(ResourceService[Contact, ContactCreate, ContactUpdate]):
    """Kait: `validate(values, record)` sebelum simpan dan `before_delete(record)`."""

    repository = ContactRepository
