"""Provisioning tenant (ADR 0008 §8): satu-satunya jalur pembuatan tenant untuk kode aplikasi.

`provision_tenant` membuat tenant, memasang 10 role template, (bila ada) membership Owner dengan
`scope_all`, dan paket default **trial** (ADR 0020, keputusan PO 26 Des 2026) — satu transaksi,
tanpa commit (milik pemanggil). Hanya untuk pendaftaran mandiri (`signup.py`), seed, dan test. Role
runtime membuat tenant lewat fungsi `platform_create_tenant` (ADR 0022). Owner harus punya email
yang terbukti miliknya (#289): akun dari tautan undangan salinan bisa dibuat orang lain. Tenant
pilot buatan platform dipindah ke paket lain lewat `scripts/plan.py`.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.iam.registry import registry
from app.core.plans.service import start_trial
from app.core.tenancy.context import tenant_context
from app.core.tenancy.session import ensure_tenant_bound
from app.modules.auth.services import is_email_verified
from app.modules.iam import services
from app.modules.iam.models import Role
from app.modules.iam.templates import TEMPLATES
from app.modules.org.models import Tenant
from app.modules.org.services import register_tenant


class OwnerEmailUnverified(ValueError):
    """Calon Owner belum membuktikan emailnya (daftar lewat undangan email, atau reset password)."""


async def install_role_templates(session: AsyncSession) -> dict[str, Role]:
    """Pasang template yang belum ada di tenant konteks (idempoten per `template_key`)."""
    await ensure_tenant_bound(session)
    repo = services.RoleRepository(session)
    existing = await repo.templates()
    for template in TEMPLATES:
        if template.key in existing:
            continue
        existing[template.key] = await repo.create(
            {
                "name": template.name,
                "description": template.description,
                "template_key": template.key,
                "grants_all": template.grants_all,
                "permissions": [] if template.grants_all else template.expand(registry),
            }
        )
    return existing


async def provision_tenant(
    session: AsyncSession, *, name: str, slug: str, owner_user_id: UUID | None = None
) -> Tenant:
    if owner_user_id is not None and not await is_email_verified(session, owner_user_id):
        raise OwnerEmailUnverified(str(owner_user_id))
    tenant = await register_tenant(session, name=name, slug=slug)
    with tenant_context(tenant.id, user_id=owner_user_id):
        roles = await install_role_templates(session)
        # Paket dulu: kursi Owner dicek terhadap batas trial (tanpa paket = fail-closed, ADR 0020).
        await start_trial(session)
        if owner_user_id is not None:
            await services.create_membership(
                session, user_id=owner_user_id, scope_all=True, role_ids=[roles["owner"].id]
            )
        services.audit(
            session,
            "iam.tenant_provisioned",
            owner_user_id,
            {"roles": len(roles), "owner_user_id": str(owner_user_id) if owner_user_id else None},
        )
    return tenant
