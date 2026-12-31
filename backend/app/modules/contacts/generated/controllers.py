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
from app.modules.approval.submission import Approvals, commit_and_notify, submit_record
from app.modules.contacts.address_service import AddressService
from app.modules.contacts.category_service import CategoryService
from app.modules.contacts.contact_service import ContactService
from app.modules.contacts.generated import resources as _resources  # noqa: F401
from app.modules.contacts.generated.schemas import (
    AddressCreate,
    AddressPage,
    AddressRead,
    AddressUpdate,
    CategoryCreate,
    CategoryPage,
    CategoryRead,
    CategoryUpdate,
    ContactCreate,
    ContactPage,
    ContactRead,
    ContactUpdate,
    PaymentTermCreate,
    PaymentTermPage,
    PaymentTermRead,
    PaymentTermUpdate,
    PersonCreate,
    PersonPage,
    PersonRead,
    PersonUpdate,
)
from app.modules.contacts.payment_term_service import PaymentTermService
from app.modules.contacts.person_service import PersonService
from app.modules.enablement.guard import require_module
from app.modules.iam.access import AccessContext, match_active_company, require_permission

router = APIRouter(prefix="/contacts", tags=["contacts"])

Session = Annotated[AsyncSession, Depends(get_session)]
Params = Annotated[ListParams, Depends(list_params_dependency())]
Export = Annotated[ExportParams, Depends(export_params)]
Import = Annotated[ImportParams, Depends(import_params)]
# Ditulis setelah izin di tiap endpoint: izinlah yang menetapkan tenant (ADR 0012 §4).
Module = Annotated[None, Depends(require_module("contacts"))]


def _perm(code: str) -> object:
    return Depends(require_permission(code))


@router.get("/categories", response_model=CategoryPage)
async def list_categories(
    access: Annotated[AccessContext, _perm("contacts.category.view")],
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
    access: Annotated[AccessContext, _perm("contacts.category.create")],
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
    access: Annotated[AccessContext, _perm("contacts.category.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "contacts.category"), request
    )


@router.post(
    "/categories/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_categories(
    access: Annotated[AccessContext, _perm("contacts.category.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "contacts.category")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/categories/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_categories(
    access: Annotated[AccessContext, _perm("contacts.category.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
) -> Response:
    out = await export_resource(session, access, "contacts.category", params, export)
    await session.commit()  # event audit `export`
    return out


@router.get("/categories/{category_id}", response_model=CategoryRead)
async def get_category(
    category_id: UUID,
    access: Annotated[AccessContext, _perm("contacts.category.view")],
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
    access: Annotated[AccessContext, _perm("contacts.category.edit")],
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
    _: Annotated[AccessContext, _perm("contacts.category.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await CategoryService(session).soft_delete(category_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/contacts", response_model=ContactPage)
async def list_contacts(
    access: Annotated[AccessContext, _perm("contacts.contact.view")],
    _module: Module,
    session: Session,
    params: Params,
    company_id: UUID | None = None,
    category_id: UUID | None = None,
    branch_id: UUID | None = None,
    payment_term_id: UUID | None = None,
) -> ContactPage:
    result = await ContactService(session).list(
        params,
        access.permissions,
        access=access,
        company_id=company_id,
        category_id=category_id,
        branch_id=branch_id,
        payment_term_id=payment_term_id,
    )
    items = await read_records(ContactRead, result.items, session, access)
    return ContactPage(**page_meta(result), items=items)


@router.post("/contacts", response_model=ContactRead, status_code=status.HTTP_201_CREATED)
async def create_contact(
    body: ContactCreate,
    access: Annotated[AccessContext, _perm("contacts.contact.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> ContactRead:
    match_active_company(access, body.company_id)
    record = await ContactService(session).create(body, access=access)
    (out,) = await read_records(ContactRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/contacts/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def contact_import_template(
    access: Annotated[AccessContext, _perm("contacts.contact.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "contacts.contact"), request
    )


@router.post(
    "/contacts/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_contacts(
    access: Annotated[AccessContext, _perm("contacts.contact.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "contacts.contact")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/contacts/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_contacts(
    access: Annotated[AccessContext, _perm("contacts.contact.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
    company_id: UUID | None = None,
    category_id: UUID | None = None,
    branch_id: UUID | None = None,
    payment_term_id: UUID | None = None,
) -> Response:
    out = await export_resource(
        session,
        access,
        "contacts.contact",
        params,
        export,
        company_id=company_id,
        category_id=category_id,
        branch_id=branch_id,
        payment_term_id=payment_term_id,
    )
    await session.commit()  # event audit `export`
    return out


@router.get("/contacts/{contact_id}", response_model=ContactRead)
async def get_contact(
    contact_id: UUID,
    access: Annotated[AccessContext, _perm("contacts.contact.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> ContactRead:
    record = await ContactService(session).get(contact_id)
    (out,) = await read_records(ContactRead, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("/contacts/{contact_id}", response_model=ContactRead)
async def update_contact(
    contact_id: UUID,
    body: ContactUpdate,
    access: Annotated[AccessContext, _perm("contacts.contact.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> ContactRead:
    record = await ContactService(session).update(
        contact_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(ContactRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/contacts/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contact(
    contact_id: UUID,
    _: Annotated[AccessContext, _perm("contacts.contact.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await ContactService(session).soft_delete(contact_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/contacts/{contact_id}/submit", response_model=ContactRead)
async def submit_contact(
    contact_id: UUID,
    access: Annotated[AccessContext, _perm("contacts.contact.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    approvals: Approvals,
    response: Response,
) -> ContactRead:
    service = ContactService(session)
    outcome = await submit_record(service, approvals, contact_id, expected_version=version)
    (out,) = await read_records(ContactRead, [await service.get(contact_id)], session, access)
    await commit_and_notify(approvals, outcome)
    set_etag(response, out.version)
    return out


@router.get("/addresses", response_model=AddressPage)
async def list_addresses(
    access: Annotated[AccessContext, _perm("contacts.address.view")],
    _module: Module,
    session: Session,
    params: Params,
    company_id: UUID | None = None,
    contact_id: UUID | None = None,
    branch_id: UUID | None = None,
) -> AddressPage:
    result = await AddressService(session).list(
        params,
        access.permissions,
        access=access,
        company_id=company_id,
        contact_id=contact_id,
        branch_id=branch_id,
    )
    items = await read_records(AddressRead, result.items, session, access)
    return AddressPage(**page_meta(result), items=items)


@router.post("/addresses", response_model=AddressRead, status_code=status.HTTP_201_CREATED)
async def create_address(
    body: AddressCreate,
    access: Annotated[AccessContext, _perm("contacts.address.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> AddressRead:
    match_active_company(access, body.company_id)
    record = await AddressService(session).create(body, access=access)
    (out,) = await read_records(AddressRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/addresses/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def address_import_template(
    access: Annotated[AccessContext, _perm("contacts.address.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "contacts.address"), request
    )


@router.post(
    "/addresses/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_addresses(
    access: Annotated[AccessContext, _perm("contacts.address.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "contacts.address")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/addresses/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_addresses(
    access: Annotated[AccessContext, _perm("contacts.address.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
    company_id: UUID | None = None,
    contact_id: UUID | None = None,
    branch_id: UUID | None = None,
) -> Response:
    out = await export_resource(
        session,
        access,
        "contacts.address",
        params,
        export,
        company_id=company_id,
        contact_id=contact_id,
        branch_id=branch_id,
    )
    await session.commit()  # event audit `export`
    return out


@router.get("/addresses/{address_id}", response_model=AddressRead)
async def get_address(
    address_id: UUID,
    access: Annotated[AccessContext, _perm("contacts.address.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> AddressRead:
    record = await AddressService(session).get(address_id)
    (out,) = await read_records(AddressRead, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("/addresses/{address_id}", response_model=AddressRead)
async def update_address(
    address_id: UUID,
    body: AddressUpdate,
    access: Annotated[AccessContext, _perm("contacts.address.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> AddressRead:
    record = await AddressService(session).update(
        address_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(AddressRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_address(
    address_id: UUID,
    _: Annotated[AccessContext, _perm("contacts.address.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await AddressService(session).soft_delete(address_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/persons", response_model=PersonPage)
async def list_persons(
    access: Annotated[AccessContext, _perm("contacts.person.view")],
    _module: Module,
    session: Session,
    params: Params,
    company_id: UUID | None = None,
    contact_id: UUID | None = None,
    branch_id: UUID | None = None,
) -> PersonPage:
    result = await PersonService(session).list(
        params,
        access.permissions,
        access=access,
        company_id=company_id,
        contact_id=contact_id,
        branch_id=branch_id,
    )
    items = await read_records(PersonRead, result.items, session, access)
    return PersonPage(**page_meta(result), items=items)


@router.post("/persons", response_model=PersonRead, status_code=status.HTTP_201_CREATED)
async def create_person(
    body: PersonCreate,
    access: Annotated[AccessContext, _perm("contacts.person.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> PersonRead:
    match_active_company(access, body.company_id)
    record = await PersonService(session).create(body, access=access)
    (out,) = await read_records(PersonRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/persons/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def person_import_template(
    access: Annotated[AccessContext, _perm("contacts.person.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "contacts.person"), request
    )


@router.post(
    "/persons/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_persons(
    access: Annotated[AccessContext, _perm("contacts.person.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "contacts.person")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/persons/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_persons(
    access: Annotated[AccessContext, _perm("contacts.person.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
    company_id: UUID | None = None,
    contact_id: UUID | None = None,
    branch_id: UUID | None = None,
) -> Response:
    out = await export_resource(
        session,
        access,
        "contacts.person",
        params,
        export,
        company_id=company_id,
        contact_id=contact_id,
        branch_id=branch_id,
    )
    await session.commit()  # event audit `export`
    return out


@router.get("/persons/{person_id}", response_model=PersonRead)
async def get_person(
    person_id: UUID,
    access: Annotated[AccessContext, _perm("contacts.person.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> PersonRead:
    record = await PersonService(session).get(person_id)
    (out,) = await read_records(PersonRead, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("/persons/{person_id}", response_model=PersonRead)
async def update_person(
    person_id: UUID,
    body: PersonUpdate,
    access: Annotated[AccessContext, _perm("contacts.person.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> PersonRead:
    record = await PersonService(session).update(
        person_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(PersonRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/persons/{person_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_person(
    person_id: UUID,
    _: Annotated[AccessContext, _perm("contacts.person.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await PersonService(session).soft_delete(person_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/payment-terms", response_model=PaymentTermPage)
async def list_payment_terms(
    access: Annotated[AccessContext, _perm("contacts.payment_term.view")],
    _module: Module,
    session: Session,
    params: Params,
) -> PaymentTermPage:
    result = await PaymentTermService(session).list(params, access.permissions, access=access)
    items = await read_records(PaymentTermRead, result.items, session, access)
    return PaymentTermPage(**page_meta(result), items=items)


@router.post("/payment-terms", response_model=PaymentTermRead, status_code=status.HTTP_201_CREATED)
async def create_payment_term(
    body: PaymentTermCreate,
    access: Annotated[AccessContext, _perm("contacts.payment_term.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> PaymentTermRead:
    record = await PaymentTermService(session).create(body, access=access)
    (out,) = await read_records(PaymentTermRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.get("/payment-terms/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def payment_term_import_template(
    access: Annotated[AccessContext, _perm("contacts.payment_term.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(
        session, access, ResourceImport(session, access, "contacts.payment_term"), request
    )


@router.post(
    "/payment-terms/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_payment_terms(
    access: Annotated[AccessContext, _perm("contacts.payment_term.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "contacts.payment_term")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


@router.get("/payment-terms/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_payment_terms(
    access: Annotated[AccessContext, _perm("contacts.payment_term.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
) -> Response:
    out = await export_resource(session, access, "contacts.payment_term", params, export)
    await session.commit()  # event audit `export`
    return out


@router.get("/payment-terms/{payment_term_id}", response_model=PaymentTermRead)
async def get_payment_term(
    payment_term_id: UUID,
    access: Annotated[AccessContext, _perm("contacts.payment_term.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> PaymentTermRead:
    record = await PaymentTermService(session).get(payment_term_id)
    (out,) = await read_records(PaymentTermRead, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("/payment-terms/{payment_term_id}", response_model=PaymentTermRead)
async def update_payment_term(
    payment_term_id: UUID,
    body: PaymentTermUpdate,
    access: Annotated[AccessContext, _perm("contacts.payment_term.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> PaymentTermRead:
    record = await PaymentTermService(session).update(
        payment_term_id, body, expected_version=version, access=access
    )
    (out,) = await read_records(PaymentTermRead, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("/payment-terms/{payment_term_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_payment_term(
    payment_term_id: UUID,
    _: Annotated[AccessContext, _perm("contacts.payment_term.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await PaymentTermService(session).soft_delete(payment_term_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
