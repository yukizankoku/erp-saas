# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.framework.resource import ResourceRepository
from app.modules.accounting.generated.models import Account


class AccountRepository(ResourceRepository[Account]):
    model = Account
