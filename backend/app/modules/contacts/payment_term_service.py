"""Aturan bisnis contacts.payment_term. Berkas ini milik Anda: generator tidak menimpanya."""

from app.framework.resource import ResourceService
from app.modules.contacts.generated.models import PaymentTerm
from app.modules.contacts.generated.repositories import PaymentTermRepository
from app.modules.contacts.generated.schemas import PaymentTermCreate, PaymentTermUpdate


class PaymentTermService(ResourceService[PaymentTerm, PaymentTermCreate, PaymentTermUpdate]):
    """Kait: `validate(values, record)` sebelum simpan dan `before_delete(record)`."""

    repository = PaymentTermRepository
