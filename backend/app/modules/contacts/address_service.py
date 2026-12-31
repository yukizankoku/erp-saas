"""Aturan bisnis contacts.address. Berkas ini milik Anda: generator tidak menimpanya."""

from app.framework.resource import ResourceService
from app.modules.contacts.generated.models import Address
from app.modules.contacts.generated.repositories import AddressRepository
from app.modules.contacts.generated.schemas import AddressCreate, AddressUpdate


class AddressService(ResourceService[Address, AddressCreate, AddressUpdate]):
    """Kait: `validate(values, record)` sebelum simpan dan `before_delete(record)`."""

    repository = AddressRepository
