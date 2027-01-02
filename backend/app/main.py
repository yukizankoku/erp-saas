"""Titik masuk aplikasi FastAPI."""

import logging
import time

from fastapi import Depends, FastAPI, Response, status
from pydantic import BaseModel
from sqlalchemy import text

from app import __version__
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.iam.markers import public_endpoint
from app.core.internal_api import router as internal_router
from app.core.logging import configure_logging
from app.core.ports.providers import warn_unsafe_backends

# Mendaftarkan listener `after_begin` (set_config app.tenant_id per transaksi) untuk semua Session.
from app.core.tenancy import session as _tenancy_session  # noqa: F401
from app.framework.attachments import gc as _attachments_gc  # noqa: F401  (daftar job handler)
from app.framework.audit.middleware import AuditContextMiddleware, internal_error_response
from app.framework.body_limit import BodyLimitMiddleware, refuse_oversized
from app.framework.documents import check_documents
from app.framework.errors import register_record_error_handlers
from app.framework.local_storage import local_storage_routes_enabled
from app.framework.local_storage import router as local_storage_router
from app.framework.resource_attachments import register_resource_attachments
from app.framework.resource_registry import resources
from app.modules import generated
from app.modules.accounting.controllers import router as accounting_router
from app.modules.accounting.journal_controllers import router as journal_router
from app.modules.approval.controllers import router as approval_router
from app.modules.approval.role_usage import register_approval_role_usage
from app.modules.attachments.controllers import router as attachments_router
from app.modules.audit.controllers import router as audit_router
from app.modules.auth.controllers import client_ip
from app.modules.auth.controllers import router as auth_router
from app.modules.currency.controllers import router as currency_router
from app.modules.enablement.controllers import router as modules_router
from app.modules.fields.controllers import router as fields_router
from app.modules.fields.role_usage import register_custom_field_role_usage
from app.modules.iam.controllers import router as iam_router
from app.modules.iam.tenant_access import IamTenantAccess
from app.modules.meta.controllers import router as meta_router
from app.modules.notifications.controllers import router as notifications_router
from app.modules.numbering.controllers import router as numbering_router
from app.modules.org.attachments import register_attachment_access
from app.modules.org.controllers import router as org_router
from app.modules.org.custom_fields import register_custom_fields
from app.modules.plans.controllers import router as plans_router
from app.modules.recycle.controllers import router as recycle_router
from app.modules.registry import (
    module_registry,
)  # memuat+validasi manifest (fail fast); sebelum route
from app.modules.views.controllers import router as views_router

logger = logging.getLogger(__name__)


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    environment: str


class DatabaseHealthResponse(BaseModel):
    status: str
    database: str | None = None
    latency_ms: float | None = None


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings)
    app = FastAPI(
        title=f"{settings.app_name} API",
        version=__version__,
        openapi_url=f"{settings.api_prefix}/openapi.json",
        docs_url=f"{settings.api_prefix}/docs",
        redoc_url=None,
        dependencies=[Depends(refuse_oversized)],
    )
    register_record_error_handlers(app)
    app.add_exception_handler(Exception, internal_error_response)
    app.add_middleware(BodyLimitMiddleware)  # di dalam konteks audit: 413 tetap ber-request id
    # IP klien: logika CLIENT_IP_HEADER milik auth (tanpa model kepercayaan baru; ADR 0010 §4).
    app.add_middleware(
        AuditContextMiddleware, ip_resolver=lambda request: client_ip(request, settings)
    )
    logger.info("modules loaded: %s", ", ".join(module_registry.topological_order()))
    warn_unsafe_backends(settings)
    register_attachment_access()
    register_custom_fields()
    register_approval_role_usage()
    register_custom_field_role_usage()
    # Titik rakit: `auth` memakai port keanggotaan yang diimplementasikan `iam` (ADR 0008 §1).
    app.state.tenant_access = IamTenantAccess()
    app.include_router(auth_router, prefix=settings.api_prefix)
    app.include_router(approval_router, prefix=settings.api_prefix)
    app.include_router(attachments_router, prefix=settings.api_prefix)
    app.include_router(audit_router, prefix=settings.api_prefix)
    app.include_router(org_router, prefix=settings.api_prefix)
    app.include_router(iam_router, prefix=settings.api_prefix)
    app.include_router(currency_router, prefix=settings.api_prefix)
    app.include_router(numbering_router, prefix=settings.api_prefix)
    app.include_router(fields_router, prefix=settings.api_prefix)
    app.include_router(modules_router, prefix=settings.api_prefix)
    app.include_router(meta_router, prefix=settings.api_prefix)
    app.include_router(plans_router, prefix=settings.api_prefix)
    app.include_router(notifications_router, prefix=settings.api_prefix)
    app.include_router(recycle_router, prefix=settings.api_prefix)
    app.include_router(views_router, prefix=settings.api_prefix)
    app.include_router(accounting_router, prefix=settings.api_prefix)
    app.include_router(journal_router, prefix=settings.api_prefix)
    for generated_router in generated.generated_routers():
        app.include_router(generated_router, prefix=settings.api_prefix)
    resources.check()
    check_documents()
    register_resource_attachments()
    app.include_router(internal_router, prefix="/api")  # /api/internal/* (bukan versi publik)
    if local_storage_routes_enabled(settings):  # URL bertanda tangan adapter dev (#161)
        app.include_router(local_storage_router)

    @app.get(
        f"{settings.api_prefix}/health",
        response_model=HealthResponse,
        tags=["system"],
        dependencies=[Depends(public_endpoint)],
    )
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            app=settings.app_name,
            version=__version__,
            environment=settings.environment,
        )

    @app.get(
        f"{settings.api_prefix}/health/db",
        response_model=DatabaseHealthResponse,
        tags=["system"],
        dependencies=[Depends(public_endpoint)],
        responses={503: {"model": DatabaseHealthResponse}},
    )
    async def health_db(response: Response) -> DatabaseHealthResponse:
        """Readiness: menjalankan query nyata ke database (Neon) dan mengukur latensinya."""
        if not settings.database_url:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return DatabaseHealthResponse(status="not_configured")
        started = time.perf_counter()
        try:
            async with get_engine().connect() as conn:
                database = (await conn.execute(text("SELECT current_database()"))).scalar_one()
        except Exception:
            logger.exception("Database health check failed")
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return DatabaseHealthResponse(status="error")
        latency = round((time.perf_counter() - started) * 1000, 1)
        return DatabaseHealthResponse(status="ok", database=database, latency_ms=latency)

    return app


app = create_app()
