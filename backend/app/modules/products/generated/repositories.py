# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.framework.resource import ResourceRepository
from app.modules.products.generated.models import Category, Product, ProductUnit, Unit


class ProductRepository(ResourceRepository[Product]):
    model = Product


class CategoryRepository(ResourceRepository[Category]):
    model = Category


class UnitRepository(ResourceRepository[Unit]):
    model = Unit


class ProductUnitRepository(ResourceRepository[ProductUnit]):
    model = ProductUnit
