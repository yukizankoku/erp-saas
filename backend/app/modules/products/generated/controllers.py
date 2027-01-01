# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.iam.markers import allow_when_archived
from app.framework.body_limit import SELF_LIMITED
from app.framework.http_version import IfMatch, set_etag
from app.framework.list_export import EXPORT_RESPONSES, ExportParams, export_params
from app.framework.list_import import (
    IMPORT_BODY,
    IMPORT_RESPONSES,
    TEMPLATE_RESPONSES,
    ImportParams,
    ImportReport,
    import_file,
    import_params,
    import_template,
)
from app.framework.list_query import ListParams, list_params_dependency
from app.framework.resource import page_meta, read_records
from app.framework.resource_files import ResourceImport, export_resource
from app.modules.enablement.guard import require_module
from app.modules.iam.access import AccessContext, match_active_company, require_permission
from app.modules.products.category_service import CategoryService
from app.modules.products.generated import resources as _resources  # noqa: F401
from app.modules.products.generated.schemas import (
    CategoryCreate,
    CategoryPage,
    CategoryRead,
    CategoryUpdate,
    ProductCreate,
    ProductPage,
    ProductRead,
    ProductUnitCreate,
    ProductUnitPage,
    ProductUnitRead,
    ProductUnitUpdate,
    ProductUpdate,
    UnitCreate,
    UnitPage,
    UnitRead,
    UnitUpdate,
)
from app.modules.products.product_service import ProductService
from app.modules.products.product_unit_service import ProductUnitService
from app.modules.products.unit_service import UnitService

router = APIRouter(prefix="/products", tags=["products"])

Session = Annotated[AsyncSession, Depends(get_session)]
Params = Annotated[ListParams, Depends(list_params_dependency())]
Export = Annotated[ExportParams, Depends(export_params)]
Import = Annotated[ImportParams, Depends(import_params)]
# Ditulis setelah izin di tiap endpoint: izinlah yang menetapkan tenant (ADR 0012 §4).
Module = Annotated[None, Depends(require_module("products"))]


def _perm(code: str) -> object:
    return Depends(require_permission(code))


@router.get("/products", response_model=ProductPage)
async def list_products(
    access: Annotated[AccessContext, _perm("products.product.view")],
    _module: Module,
    session: Session,
    params: Params,
    company_id: UUID | None = None,
    unit_id: UUID | None = None,
    category_id: UUID | None = None,
) -> ProductPage:
    result = await ProductService(session).list(
        params,
        access.permissions,
        access=access,
        company_id=company_id,
        unit_id=unit_id,
        category_id=category_id,
    )
    items = await read_records(ProductRead, result.items, session, access)
    return ProductPage(**page_meta(result), items=items)


@router.post("/products", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
async def create_product(
    body: ProductCreate,
    access: Annotated[AccessContext, _perm("products.product.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> ProductRead:
    match_active_company(access, body.company_id)
    record = await ProductService(session).create(body, access=access)
    (out,) = await read_records(ProductRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/products/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def product_import_template(
    access: Annotated[AccessContext, _perm("products.product.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "products.product"), request
    )


@router.post(
    "/products/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_products(
    access: Annotated[AccessContext, _perm("products.product.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "products.product")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/products/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_products(
    access: Annotated[AccessContext, _perm("products.product.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
    company_id: UUID | None = None,
    unit_id: UUID | None = None,
    category_id: UUID | None = None,
) -> Response:
    out = await export_resource(
        session,
        access,
        "products.product",
        params,
        export,
        company_id=company_id,
        unit_id=unit_id,
        category_id=category_id,
    )
    await session.commit()  # event audit `export`
    return out


@router.get("/products/{product_id}", response_model=ProductRead)
async def get_product(
    product_id: UUID,
    access: Annotated[AccessContext, _perm("products.product.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> ProductRead:
    record = await ProductService(session).get(product_id)
    (out,) = await read_records(ProductRead, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("/products/{product_id}", response_model=ProductRead)
async def update_product(
    product_id: UUID,
    body: ProductUpdate,
    access: Annotated[AccessContext, _perm("products.product.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> ProductRead:
    record = await ProductService(session).update(
        product_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(ProductRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product(
    product_id: UUID,
    _: Annotated[AccessContext, _perm("products.product.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await ProductService(session).soft_delete(product_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/categories", response_model=CategoryPage)
async def list_categories(
    access: Annotated[AccessContext, _perm("products.category.view")],
    _module: Module,
    session: Session,
    params: Params,
) -> CategoryPage:
    result = await CategoryService(session).list(params, access.permissions, access=access)
    items = await read_records(CategoryRead, result.items, session, access)
    return CategoryPage(**page_meta(result), items=items)


@router.post("/categories", response_model=CategoryRead, status_code=status.HTTP_201_CREATED)
async def create_category(
    body: CategoryCreate,
    access: Annotated[AccessContext, _perm("products.category.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> CategoryRead:
    record = await CategoryService(session).create(body, access=access)
    (out,) = await read_records(CategoryRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/categories/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def category_import_template(
    access: Annotated[AccessContext, _perm("products.category.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "products.category"), request
    )


@router.post(
    "/categories/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_categories(
    access: Annotated[AccessContext, _perm("products.category.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "products.category")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/categories/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_categories(
    access: Annotated[AccessContext, _perm("products.category.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
) -> Response:
    out = await export_resource(session, access, "products.category", params, export)
    await session.commit()  # event audit `export`
    return out


@router.get("/categories/{category_id}", response_model=CategoryRead)
async def get_category(
    category_id: UUID,
    access: Annotated[AccessContext, _perm("products.category.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> CategoryRead:
    record = await CategoryService(session).get(category_id)
    (out,) = await read_records(CategoryRead, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("/categories/{category_id}", response_model=CategoryRead)
async def update_category(
    category_id: UUID,
    body: CategoryUpdate,
    access: Annotated[AccessContext, _perm("products.category.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> CategoryRead:
    record = await CategoryService(session).update(
        category_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(CategoryRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_category(
    category_id: UUID,
    _: Annotated[AccessContext, _perm("products.category.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await CategoryService(session).soft_delete(category_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/units", response_model=UnitPage)
async def list_units(
    access: Annotated[AccessContext, _perm("products.unit.view")],
    _module: Module,
    session: Session,
    params: Params,
    base_unit_id: UUID | None = None,
) -> UnitPage:
    result = await UnitService(session).list(
        params, access.permissions, access=access, base_unit_id=base_unit_id
    )
    items = await read_records(UnitRead, result.items, session, access)
    return UnitPage(**page_meta(result), items=items)


@router.post("/units", response_model=UnitRead, status_code=status.HTTP_201_CREATED)
async def create_unit(
    body: UnitCreate,
    access: Annotated[AccessContext, _perm("products.unit.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> UnitRead:
    record = await UnitService(session).create(body, access=access)
    (out,) = await read_records(UnitRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/units/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def unit_import_template(
    access: Annotated[AccessContext, _perm("products.unit.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "products.unit"), request
    )


@router.post(
    "/units/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_units(
    access: Annotated[AccessContext, _perm("products.unit.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "products.unit")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/units/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_units(
    access: Annotated[AccessContext, _perm("products.unit.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
    base_unit_id: UUID | None = None,
) -> Response:
    out = await export_resource(
        session, access, "products.unit", params, export, base_unit_id=base_unit_id
    )
    await session.commit()  # event audit `export`
    return out


@router.get("/units/{unit_id}", response_model=UnitRead)
async def get_unit(
    unit_id: UUID,
    access: Annotated[AccessContext, _perm("products.unit.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> UnitRead:
    record = await UnitService(session).get(unit_id)
    (out,) = await read_records(UnitRead, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("/units/{unit_id}", response_model=UnitRead)
async def update_unit(
    unit_id: UUID,
    body: UnitUpdate,
    access: Annotated[AccessContext, _perm("products.unit.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> UnitRead:
    record = await UnitService(session).update(
        unit_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(UnitRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/units/{unit_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_unit(
    unit_id: UUID,
    _: Annotated[AccessContext, _perm("products.unit.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await UnitService(session).soft_delete(unit_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/product-units", response_model=ProductUnitPage)
async def list_product_units(
    access: Annotated[AccessContext, _perm("products.product_unit.view")],
    _module: Module,
    session: Session,
    params: Params,
    company_id: UUID | None = None,
    product_id: UUID | None = None,
    unit_id: UUID | None = None,
) -> ProductUnitPage:
    result = await ProductUnitService(session).list(
        params,
        access.permissions,
        access=access,
        company_id=company_id,
        product_id=product_id,
        unit_id=unit_id,
    )
    items = await read_records(ProductUnitRead, result.items, session, access)
    return ProductUnitPage(**page_meta(result), items=items)


@router.post("/product-units", response_model=ProductUnitRead, status_code=status.HTTP_201_CREATED)
async def create_product_unit(
    body: ProductUnitCreate,
    access: Annotated[AccessContext, _perm("products.product_unit.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> ProductUnitRead:
    match_active_company(access, body.company_id)
    record = await ProductUnitService(session).create(body, access=access)
    (out,) = await read_records(ProductUnitRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/product-units/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def product_unit_import_template(
    access: Annotated[AccessContext, _perm("products.product_unit.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "products.product_unit"), request
    )


@router.post(
    "/product-units/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_product_units(
    access: Annotated[AccessContext, _perm("products.product_unit.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "products.product_unit")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/product-units/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_product_units(
    access: Annotated[AccessContext, _perm("products.product_unit.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
    company_id: UUID | None = None,
    product_id: UUID | None = None,
    unit_id: UUID | None = None,
) -> Response:
    out = await export_resource(
        session,
        access,
        "products.product_unit",
        params,
        export,
        company_id=company_id,
        product_id=product_id,
        unit_id=unit_id,
    )
    await session.commit()  # event audit `export`
    return out


@router.get("/product-units/{product_unit_id}", response_model=ProductUnitRead)
async def get_product_unit(
    product_unit_id: UUID,
    access: Annotated[AccessContext, _perm("products.product_unit.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> ProductUnitRead:
    record = await ProductUnitService(session).get(product_unit_id)
    (out,) = await read_records(ProductUnitRead, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("/product-units/{product_unit_id}", response_model=ProductUnitRead)
async def update_product_unit(
    product_unit_id: UUID,
    body: ProductUnitUpdate,
    access: Annotated[AccessContext, _perm("products.product_unit.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> ProductUnitRead:
    record = await ProductUnitService(session).update(
        product_unit_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(ProductUnitRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/product-units/{product_unit_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product_unit(
    product_unit_id: UUID,
    _: Annotated[AccessContext, _perm("products.product_unit.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await ProductUnitService(session).soft_delete(product_unit_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
