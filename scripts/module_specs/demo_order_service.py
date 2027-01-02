"""Isi `demo/order_service.py` yang ditulis tangan (ADR 0024).

Disalin `scripts/check_generator.sh` menimpa kerangka hasil generate di salinan repo.
"""

from decimal import Decimal
from typing import Any

from app.framework.resource import ResourceService
from app.modules.demo.generated.models import Order
from app.modules.demo.generated.repositories import OrderRepository
from app.modules.demo.generated.schemas import OrderCreate, OrderUpdate


class OrderService(ResourceService[Order, OrderCreate, OrderUpdate]):
    repository = OrderRepository

    async def prepare_lines(
        self, values: dict[str, Any], lines: list[dict[str, Any]], record: Order | None
    ) -> None:
        for row in lines:
            row["amount"] = row["quantity"] * row["price"]
        values["total"] = sum((row["amount"] for row in lines), Decimal(0))
