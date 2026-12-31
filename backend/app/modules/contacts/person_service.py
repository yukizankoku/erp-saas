"""Aturan bisnis contacts.person. Berkas ini milik Anda: generator tidak menimpanya."""

from app.framework.resource import ResourceService
from app.modules.contacts.generated.models import Person
from app.modules.contacts.generated.repositories import PersonRepository
from app.modules.contacts.generated.schemas import PersonCreate, PersonUpdate


class PersonService(ResourceService[Person, PersonCreate, PersonUpdate]):
    """Kait: `validate(values, record)` sebelum simpan dan `before_delete(record)`."""

    repository = PersonRepository
