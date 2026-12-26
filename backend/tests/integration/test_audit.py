# ruff: noqa: S608  # SQL uji dari konstanta/nama partisi hasil katalog, bukan input pengguna
"""Audit trail pada PostgreSQL nyata dengan RLS (CORE-AUD-01/02/04; ADR 0010).

Role aplikasi uji (`app_rls_test`) mendapat hak persis seperti `app_runtime` di migrasi 0009
(`GRANTS_SQL`): induk SELECT + INSERT, partisi tanpa hak.
"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.ids import uuid7
from app.core.tenancy.context import TenantContextMissing, tenant_context
from app.framework.audit.context import audit_context
from app.framework.audit.recorder import record_event
from app.framework.audit.redaction import REDACTED
from app.framework.custom_fields.validated import ValidatedCustomFields
from app.modules.audit.services import (
    AuditFilters,
    AuditService,
    InvalidCursor,
    record_auth_event,
)
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.models import AuditProbe, AuditProbeRepository, Item, ItemRepository

Factory = async_sessionmaker[AsyncSession]
INSUFFICIENT_PRIVILEGE = "42501"


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


async def _rows(admin: AsyncEngine, tenant_id: UUID, **where: Any) -> list[dict[str, Any]]:
    clauses = "".join(f" AND {k} = :{k}" for k in where)
    async with admin.connect() as conn:
        result = await conn.execute(
            text(
                "SELECT * FROM audit_log WHERE tenant_id = :t"
                + clauses
                + " ORDER BY occurred_at, id"
            ),
            {"t": tenant_id, **where},
        )
        return [dict(r) for r in result.mappings()]


async def _create_probe(factory: Factory, tenant: UUID, user: UUID, **values: Any) -> AuditProbe:
    async with factory() as session:
        with tenant_context(tenant, user_id=user):
            probe = await AuditProbeRepository(session).create({"name": "p1", **values})
            await session.commit()
    return probe


async def _update(
    factory: Factory, tenant: UUID, user: UUID, probe_id: UUID, version: int, **values: Any
) -> AuditProbe:
    async with factory() as session:
        with tenant_context(tenant, user_id=user):
            probe = await AuditProbeRepository(session).update(
                probe_id, values, expected_version=version
            )
            await session.commit()
    return probe


# ---------------------------------------------------------------- pencatatan otomatis


async def test_create_writes_audit_row_with_snapshot_and_request_metadata(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user, req = uuid7(), uuid7(), uuid7().hex
    with audit_context(ip="203.0.113.7", user_agent="UA" * 400, source="api", request_id=req):
        probe = await _create_probe(
            session_factory,
            tenant,
            user,
            name="Widget",
            password_hash="argon2$secret",
            amount=Decimal("5.5000"),
        )
    (row,) = await _rows(admin_engine, tenant)
    assert (row["action"], row["entity_type"], row["entity_id"]) == (
        "create",
        "rls_test_audit_probes",
        probe.id,
    )
    assert (row["actor_user_id"], row["source"], row["ip"], row["request_id"]) == (
        user,
        "api",
        "203.0.113.7",
        req,
    )
    assert len(row["user_agent"]) == 512
    assert row["changes"]["name"] == "Widget"
    assert row["changes"]["password_hash"] == REDACTED
    assert row["changes"]["amount"] == "5.5000"
    assert "argon2" not in json.dumps(row["changes"], default=str)
    assert not {"version", "updated_at", "created_at", "tenant_id", "id"} & set(row["changes"])


async def test_update_logs_only_changed_fields_old_to_new(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user = uuid7(), uuid7()
    probe = await _create_probe(session_factory, tenant, user, name="a", status="draft")
    await _update(session_factory, tenant, user, probe.id, probe.version, name="b")
    rows = await _rows(admin_engine, tenant)
    assert [r["action"] for r in rows] == ["create", "update"]
    assert rows[1]["changes"] == {"name": {"old": "a", "new": "b"}}
    assert rows[1]["source"] == "system"  # tanpa request
    assert rows[1]["actor_user_id"] == user  # dari TenantContext


async def test_status_change_action_and_unchanged_update_writes_nothing(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user = uuid7(), uuid7()
    probe = await _create_probe(session_factory, tenant, user, status="draft")
    updated = await _update(session_factory, tenant, user, probe.id, 1, status="posted")
    await _update(session_factory, tenant, user, probe.id, updated.version, status="posted")
    rows = await _rows(admin_engine, tenant)
    assert [r["action"] for r in rows] == ["create", "status_change"]
    assert rows[1]["changes"] == {"status": {"old": "draft", "new": "posted"}}


async def test_sensitive_fields_never_logged_but_change_is_recorded(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user = uuid7(), uuid7()
    probe = await _create_probe(
        session_factory,
        tenant,
        user,
        password_hash="OLD-HASH-VALUE",
        memo="OLD-MEMO",
        internal_note="OLD-NOTE",
        custom_fields=ValidatedCustomFields.trusted({"api_token": "TOKEN-VALUE", "color": "red"}),
    )
    await _update(
        session_factory,
        tenant,
        user,
        probe.id,
        1,
        password_hash="NEW-HASH-VALUE",
        memo="NEW-MEMO",
        api_token="NEW-TOKEN",
        internal_note="NEW-NOTE",
        custom_fields=ValidatedCustomFields.trusted({"api_token": "TOKEN-2", "color": "blue"}),
    )
    rows = await _rows(admin_engine, tenant)
    blob = json.dumps([r["changes"] for r in rows], default=str)
    for leaked in ("HASH-VALUE", "MEMO", "NOTE", "TOKEN-VALUE", "TOKEN-2", "NEW-TOKEN"):
        assert leaked not in blob
    changes = rows[1]["changes"]
    assert changes["password_hash"] == {"old": REDACTED, "new": REDACTED}
    assert changes["memo"] == {"old": REDACTED, "new": REDACTED}
    assert changes["api_token"] == {"new": REDACTED} or changes["api_token"]["new"] == REDACTED
    assert "internal_note" not in changes and "internal_note" not in rows[0]["changes"]
    assert changes["custom_fields"]["new"] == {"api_token": REDACTED, "color": "blue"}
    assert rows[0]["changes"]["custom_fields"] == {"api_token": REDACTED, "color": "red"}


async def test_soft_delete_and_restore_are_distinct_actions(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user = uuid7(), uuid7()
    probe = await _create_probe(session_factory, tenant, user)
    async with session_factory() as session:
        with tenant_context(tenant, user_id=user):
            batch = await AuditProbeRepository(session).soft_delete(probe.id, expected_version=1)
            await session.commit()
    async with session_factory() as session:
        with tenant_context(tenant, user_id=user):
            row = await session.get(AuditProbe, probe.id)
            assert row is not None
            row.deleted_at = None
            row.deleted_by = None
            row.delete_batch_id = None
            await session.flush()
            await session.commit()
    rows = await _rows(admin_engine, tenant)
    assert [r["action"] for r in rows] == ["create", "delete", "restore"]
    assert rows[1]["changes"]["delete_batch_id"] == {"old": None, "new": str(batch)}
    assert rows[1]["changes"]["deleted_at"]["old"] is None
    assert rows[2]["changes"]["delete_batch_id"] == {"old": str(batch), "new": None}


async def test_audit_row_rolls_back_with_the_transaction(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user = uuid7(), uuid7()
    async with session_factory() as session:
        with tenant_context(tenant, user_id=user):
            await AuditProbeRepository(session).create({"name": "ghost"})
            await session.rollback()
    assert await _rows(admin_engine, tenant) == []


async def test_other_base_record_models_are_audited_too(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    async with session_factory() as session:
        with tenant_context(tenant):
            item = await ItemRepository(session).create({"name": "i"})
            await session.commit()
    (row,) = await _rows(admin_engine, tenant)
    assert (row["entity_type"], row["entity_id"], row["actor_user_id"]) == (
        Item.__tablename__,
        item.id,
        None,
    )


# ---------------------------------------------------------------- record_event & auth


async def test_record_event_for_print_export_import(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user, entity = uuid7(), uuid7(), uuid7()
    async with session_factory() as session:
        with tenant_context(tenant, user_id=user), audit_context(source="import", ip="10.0.0.1"):
            await record_event(
                session,
                "export",
                entity_type="invoices",
                details={"format": "xlsx", "rows": 3, "download_token": "SHOULD-NOT-LEAK"},
            )
            await record_event(session, "print", entity_type="invoices", entity_id=entity)
            with pytest.raises(ValueError):
                await record_event(session, "drop_database")
            await session.commit()
    rows = await _rows(admin_engine, tenant)
    assert [r["action"] for r in rows] == ["export", "print"]
    assert rows[0]["details"] == {"format": "xlsx", "rows": 3, "download_token": REDACTED}
    assert (rows[0]["source"], rows[0]["ip"], rows[0]["actor_user_id"]) == (
        "import",
        "10.0.0.1",
        user,
    )
    assert rows[1]["entity_id"] == entity


async def test_record_event_without_tenant_context_fails_closed(session_factory: Factory) -> None:
    async with session_factory() as session:
        with pytest.raises(TenantContextMissing):
            await record_event(session, "print")


async def test_auth_events_recorded_only_when_tenant_is_known(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user = uuid7(), uuid7()
    async with session_factory() as session:
        assert await record_auth_event(session, "login", tenant_id=None, user_id=user) is None
        await record_auth_event(
            session, "login_failed", tenant_id=tenant, user_id=user, ip="10.1.1.1",
            user_agent="UA", details={"email": "a***@example.com"},
        )  # fmt: skip
        await record_auth_event(session, "logout", tenant_id=tenant, user_id=user)
        with pytest.raises(ValueError):
            await record_auth_event(session, "create", tenant_id=tenant, user_id=user)
        await session.commit()
    rows = await _rows(admin_engine, tenant)
    assert [r["action"] for r in rows] == ["login_failed", "logout"]
    assert (rows[0]["actor_user_id"], rows[0]["ip"], rows[0]["user_agent"]) == (
        user,
        "10.1.1.1",
        "UA",
    )


# ---------------------------------------------------------------- AuditService (baca)


async def test_history_search_filters_and_cursor_pagination(session_factory: Factory) -> None:
    tenant, other = uuid7(), uuid7()
    actor_a, actor_b = uuid7(), uuid7()
    company = uuid7()
    probe = await _create_probe(session_factory, tenant, actor_a, name="h")
    await _update(session_factory, tenant, actor_b, probe.id, 1, name="h2")
    await _update(session_factory, tenant, actor_a, probe.id, 2, status="posted")
    await _create_probe(session_factory, other, uuid7(), name="foreign")
    async with session_factory() as session:
        with tenant_context(tenant, user_id=actor_a):
            await record_event(session, "print", entity_type="invoices", company_id=company)
            await session.commit()

    async with session_factory() as session:
        with tenant_context(tenant):
            svc = AuditService(session)
            hist = await svc.history("rls_test_audit_probes", probe.id, visible_since=None)
            assert [r.action for r in hist.items] == ["status_change", "update", "create"]
            assert hist.next_cursor is None

            by_actor = await svc.search(
                visible_since=None, filters=AuditFilters(actor_user_id=actor_b)
            )
            assert [r.action for r in by_actor.items] == ["update"]
            by_action = await svc.search(
                visible_since=None, filters=AuditFilters(action=["print", "create"])
            )
            assert sorted(r.action for r in by_action.items) == ["create", "print"]
            by_company = await svc.search(
                visible_since=None, filters=AuditFilters(company_id=company)
            )
            assert [r.action for r in by_company.items] == ["print"]
            now = datetime.now(UTC)
            in_range = await svc.search(
                visible_since=None,
                filters=AuditFilters(
                    date_from=now - timedelta(hours=1), date_to=now + timedelta(hours=1)
                ),
            )
            assert len(in_range.items) == 4  # hanya tenant ini; "foreign" tidak terlihat
            future = await svc.search(
                visible_since=None, filters=AuditFilters(date_from=now + timedelta(days=1))
            )
            assert future.items == []

            seen: list[UUID] = []
            cursor = None
            pages = 0
            while True:
                page = await svc.search(visible_since=None, limit=3, cursor=cursor)
                seen += [r.id for r in page.items]
                pages += 1
                cursor = page.next_cursor
                if cursor is None:
                    break
            assert pages == 2 and len(seen) == len(set(seen)) == 4
            assert all(r.tenant_id == tenant for r in in_range.items)

            with pytest.raises(InvalidCursor):
                await svc.search(visible_since=None, cursor="garbage")
            with pytest.raises(ValueError):
                await svc.search(visible_since=None, filters=AuditFilters(action="nuke"))
            with pytest.raises(ValueError):
                await svc.search(visible_since=None, limit=0)


async def test_service_search_without_tenant_fails_closed(session_factory: Factory) -> None:
    async with session_factory() as session:
        with pytest.raises(TenantContextMissing):
            await AuditService(session).search(visible_since=None)


# ---------------------------------------------------------------- RLS & hak akses


async def _seed_rows(factory: Factory, tenant: UUID, when: str) -> None:
    async with factory() as session:
        await session.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)}
        )
        await session.execute(
            text(
                "INSERT INTO audit_log (id, tenant_id, occurred_at, action, source) "
                "VALUES (:id, :t, CAST(:ts AS timestamptz), 'create', 'system')"
            ),
            {"id": uuid7(), "t": tenant, "ts": datetime.fromisoformat(when)},
        )
        await session.commit()


async def _scoped(session: AsyncSession, tenant: UUID | None) -> None:
    if tenant is not None:
        await session.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)}
        )


async def test_rls_isolates_tenants_and_fails_closed_without_context(
    session_factory: Factory,
) -> None:
    a, b = uuid7(), uuid7()
    await _seed_rows(session_factory, a, "2027-03-10 00:00:00+00")
    await _seed_rows(session_factory, b, "2027-03-10 00:00:00+00")
    async with session_factory() as session:
        await _scoped(session, a)
        tenants = (await session.execute(text("SELECT DISTINCT tenant_id FROM audit_log"))).all()
        assert [t[0] for t in tenants] == [a]
    async with session_factory() as session:  # tanpa konteks → 0 baris
        assert (await session.execute(text("SELECT count(*) FROM audit_log"))).scalar_one() == 0
    async with session_factory() as session:  # menulis untuk tenant lain ditolak WITH CHECK
        await _scoped(session, a)
        with pytest.raises(DBAPIError) as exc:
            await session.execute(
                text(
                    "INSERT INTO audit_log (id, tenant_id, action, source) "
                    "VALUES (:id, :t, 'create', 'system')"
                ),
                {"id": uuid7(), "t": b},
            )
        assert _sqlstate(exc.value) == INSUFFICIENT_PRIVILEGE
    async with session_factory() as session:  # tanpa konteks INSERT juga ditolak
        with pytest.raises(DBAPIError) as exc:
            await session.execute(
                text(
                    "INSERT INTO audit_log (id, tenant_id, action, source) "
                    "VALUES (:id, :t, 'create', 'system')"
                ),
                {"id": uuid7(), "t": a},
            )
        assert _sqlstate(exc.value) == INSUFFICIENT_PRIVILEGE


async def _partitions(admin: AsyncEngine) -> list[str]:
    async with admin.connect() as conn:
        result = await conn.execute(
            text(
                "SELECT inhrelid::regclass::text FROM pg_inherits "
                "WHERE inhparent = 'audit_log'::regclass ORDER BY 1"
            )
        )
        return [r[0] for r in result]


async def test_app_role_cannot_update_delete_truncate_audit_log_or_any_partition(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    await _seed_rows(session_factory, tenant, "2027-03-10 00:00:00+00")
    partitions = await _partitions(admin_engine)
    assert len(partitions) >= 26 and "audit_log_default" in partitions
    statements = []
    for table in ["audit_log", *partitions]:
        statements += [
            f"UPDATE {table} SET action = 'delete'",
            f"DELETE FROM {table}",
            f"TRUNCATE {table}",
        ]
    for table in partitions:  # akses langsung ke partisi: tidak ada hak sama sekali
        statements += [
            f"SELECT count(*) FROM {table}",
            f"INSERT INTO {table} (id, tenant_id, action, source) "
            f"VALUES (gen_random_uuid(), '{tenant}', 'create', 'system')",
        ]
    for statement in statements:
        async with session_factory() as session:
            await _scoped(session, tenant)
            with pytest.raises(DBAPIError) as exc:
                await session.execute(text(statement))
            assert _sqlstate(exc.value) == INSUFFICIENT_PRIVILEGE, statement
    async with session_factory() as session:  # baris tetap utuh
        await _scoped(session, tenant)
        assert (await session.execute(text("SELECT count(*) FROM audit_log"))).scalar_one() == 1


async def test_partition_policies_isolate_even_if_a_partition_were_granted(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Pertahanan berlapis: policy + FORCE ada di partisi, jadi akses langsung pun terisolasi."""
    a, b = uuid7(), uuid7()
    await _seed_rows(session_factory, a, "2027-03-10 00:00:00+00")
    await _seed_rows(session_factory, b, "2027-03-11 00:00:00+00")
    partition = "audit_log_y2027m03"
    async with admin_engine.begin() as conn:
        await conn.execute(text(f"GRANT SELECT ON {partition} TO {APP_TEST_ROLE}"))
    try:
        async with session_factory() as session:
            await _scoped(session, a)
            tenants = (await session.execute(text(f"SELECT tenant_id FROM {partition}"))).all()
            assert {t[0] for t in tenants} == {a}
        async with session_factory() as session:
            assert (
                await session.execute(text(f"SELECT count(*) FROM {partition}"))
            ).scalar_one() == 0
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"REVOKE ALL ON {partition} FROM {APP_TEST_ROLE}"))


async def test_every_partition_has_forced_rls_and_tenant_policy(admin_engine: AsyncEngine) -> None:
    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
                    "(SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid "
                    " AND p.polname = 'tenant_isolation') "
                    "FROM pg_class c WHERE c.relname = 'audit_log' OR c.oid IN ("
                    " SELECT inhrelid FROM pg_inherits WHERE inhparent = 'audit_log'::regclass)"
                )
            )
        ).all()
    assert len(rows) >= 27
    assert all(tuple(r[1:]) == (True, True, 1) for r in rows)


@pytest.mark.parametrize(
    ("occurred_at", "partition"),
    [
        ("2026-12-01 00:00:00+00", "audit_log_y2026m12"),
        ("2026-12-31 23:59:59+00", "audit_log_y2026m12"),
        ("2027-01-01 00:00:00+00", "audit_log_y2027m01"),
        ("2027-03-15 12:00:00+00", "audit_log_y2027m03"),
        ("2028-12-31 23:59:59+00", "audit_log_y2028m12"),
        ("2026-11-30 23:59:59+00", "audit_log_default"),
        ("2029-01-01 00:00:00+00", "audit_log_default"),
        ("2040-06-01 00:00:00+00", "audit_log_default"),
        ("2027-02-01 06:30:00+07", "audit_log_y2027m01"),  # batas bulan dihitung di UTC
    ],
)
async def test_row_lands_in_the_right_monthly_partition(
    session_factory: Factory, admin_engine: AsyncEngine, occurred_at: str, partition: str
) -> None:
    tenant = uuid7()
    await _seed_rows(session_factory, tenant, occurred_at)
    async with admin_engine.connect() as conn:
        landed = (
            await conn.execute(
                text("SELECT tableoid::regclass::text FROM audit_log WHERE tenant_id = :t"),
                {"t": tenant},
            )
        ).scalar_one()
    assert landed == partition


async def test_create_partition_helper_is_idempotent_and_secured(
    admin_engine: AsyncEngine, session_factory: Factory
) -> None:
    async with admin_engine.begin() as conn:
        name = (
            await conn.execute(text("SELECT audit_log_create_partition('2031-05-20')"))
        ).scalar()
        again = (
            await conn.execute(text("SELECT audit_log_create_partition('2031-05-01')"))
        ).scalar()
        flags = (
            await conn.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                    "WHERE relname = 'audit_log_y2031m05'"
                )
            )
        ).one()
        bounds = (
            await conn.execute(
                text("SELECT pg_get_expr(relpartbound, oid) FROM pg_class WHERE relname = :n"),
                {"n": name},
            )
        ).scalar_one()
    try:
        assert name == again == "audit_log_y2031m05" and tuple(flags) == (True, True)
        assert "2031-05-01 00:00:00+00" in bounds and "2031-06-01 00:00:00+00" in bounds
        async with session_factory() as session:  # app role: tak punya hak EXECUTE / partisi baru
            with pytest.raises(DBAPIError) as exc:
                await session.execute(text("SELECT audit_log_create_partition('2031-06-01')"))
            assert _sqlstate(exc.value) == INSUFFICIENT_PRIVILEGE
        await _seed_rows(session_factory, uuid7(), "2031-05-20 00:00:00+00")
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DROP TABLE IF EXISTS audit_log_y2031m05"))


async def test_check_constraints_reject_unknown_action_and_source(
    session_factory: Factory,
) -> None:
    tenant = uuid7()
    for action, source in (("hack", "system"), ("create", "hacker")):
        async with session_factory() as session:
            await _scoped(session, tenant)
            with pytest.raises(DBAPIError) as exc:
                await session.execute(
                    text(
                        "INSERT INTO audit_log (id, tenant_id, action, source) "
                        "VALUES (:id, :t, :a, :s)"
                    ),
                    {"id": uuid7(), "t": tenant, "a": action, "s": source},
                )
            assert _sqlstate(exc.value) == "23514"


async def test_odd_ip_values_cannot_break_audited_writes(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    with audit_context(ip="fe80::1%" + "eth0" * 50):
        await _create_probe(session_factory, tenant, uuid7())
    with audit_context(ip="9" * 300):
        await _create_probe(session_factory, tenant, uuid7())
    ips = [r["ip"] for r in await _rows(admin_engine, tenant)]
    assert ips[0] == "fe80::1" and len(ips[1]) == 45
