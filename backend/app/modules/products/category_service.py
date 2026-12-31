"""Aturan bisnis products.category. Berkas ini milik Anda: generator tidak menimpanya."""

from app.framework.resource import ResourceService
from app.modules.products.generated.models import Category
from app.modules.products.generated.repositories import CategoryRepository
from app.modules.products.generated.schemas import CategoryCreate, CategoryUpdate


class CategoryService(ResourceService[Category, CategoryCreate, CategoryUpdate]):
    """Kait: `validate(values, record)` sebelum simpan dan `before_delete(record)`."""

    repository = CategoryRepository
