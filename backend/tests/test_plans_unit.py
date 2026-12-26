"""Katalog paket & aturan EntitlementService tanpa database (ADR 0020 §1, §2, §4)."""

import json
import logging
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from typing import Any, get_type_hints

import pytest
from sqlalchemy import CheckConstraint

from app.core.plans.catalog import (
    EMPTY_ENTITLEMENTS,
    ENTITLEMENT_KEYS,
    LIMIT_KEYS,
    PLAN_CODES,
    PLANS,
    STATUSES,
    Entitlements,
)
from app.core.plans.models import TenantPlanAssignment
from app.core.plans.service import (
    FAIL_CLOSED_PLAN,
    EntitlementService,
    apply_overrides,
    effective_status,
)
from app.core.ports.entitlements import Entitlements as EntitlementsPort
from app.framework.audit.models import ACTIONS
from app.modules.enablement.service import build_menu
from app.modules.registry import module_registry

BACKEND_DIR = Path(__file__).resolve().parents[1]
EXPECTED_KEYS = {
    "max_users",
    "max_companies",
    "max_branches",
    "max_warehouses",
    "attachment_bytes",
    "audit_retention_days",
    "import_max_rows",
    "modules",
}


def _migration(pattern: str = "*_0018_tenant_plans.py") -> ModuleType:
    path = next((BACKEND_DIR / "migrations" / "versions").glob(pattern))
    spec = spec_from_file_location(f"migration_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _non_core() -> frozenset[str]:
    return module_registry.keys() - module_registry.core_keys()


# ------------------------------------------------------------------ katalog


def test_entitlement_keys_are_the_closed_set() -> None:
    assert {f.name for f in fields(Entitlements)} == EXPECTED_KEYS
    assert set(ENTITLEMENT_KEYS) == EXPECTED_KEYS
    assert set(LIMIT_KEYS) == EXPECTED_KEYS - {"modules"}
    assert set(PLANS) == {"trial", "starter", "business", "enterprise"}


@pytest.mark.parametrize("code", PLAN_CODES)
def test_every_plan_has_every_key_with_the_right_type(code: str) -> None:
    plan = PLANS[code]
    assert plan.code == code
    ent = plan.entitlements
    hints = get_type_hints(Entitlements)
    assert hints["modules"] == frozenset[str]
    for key in LIMIT_KEYS:
        value = getattr(ent, key)
        assert value is None or (type(value) is int and value >= 0), (code, key)
        if value is None:
            assert code == "enterprise", f"{code}.{key}: None (tanpa batas) hanya Enterprise"
    assert isinstance(ent.modules, frozenset)
    assert all(isinstance(m, str) for m in ent.modules)


@pytest.mark.parametrize("code", PLAN_CODES)
def test_plan_modules_are_registered_non_core(code: str) -> None:
    assert PLANS[code].entitlements.modules <= _non_core()


def test_enterprise_and_business_allow_every_non_core_module() -> None:
    assert PLANS["enterprise"].entitlements.modules == _non_core()
    assert PLANS["business"].entitlements.modules == _non_core()


def test_trial_matches_po_decision() -> None:
    trial = PLANS["trial"]
    ent = trial.entitlements
    assert trial.trial_days == 30 and trial.trial_duration == timedelta(days=30)
    assert (ent.max_users, ent.max_companies, ent.max_branches, ent.max_warehouses) == (5, 1, 2, 2)
    assert ent.attachment_bytes == 200 * 1024 * 1024
    assert (ent.import_max_rows, ent.audit_retention_days) == (1000, 90)
    assert all(p.trial_days is None for c, p in PLANS.items() if c != "trial")


def test_trial_function_migration_matches_catalog() -> None:
    """Durasi di fungsi SQL terbaru (0021) = katalog; badan fungsi lain identik dengan 0018 sehingga
    downgrade 0021 mengembalikan fungsi 0018 apa adanya."""
    original, latest = _migration(), _migration("*_0021_trial_30_days.py")
    assert PLANS["trial"].trial_days == latest.TRIAL_DAYS
    assert f"interval '{latest.TRIAL_DAYS} days'" in latest.start_trial_fn(latest.TRIAL_DAYS)
    assert latest.PREVIOUS_TRIAL_DAYS == original.TRIAL_DAYS
    assert latest.start_trial_fn(original.TRIAL_DAYS) == original.START_TRIAL_FN.replace(
        "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1
    )
    for bad in (0, -1, 367, True, "30"):
        with pytest.raises(ValueError):
            latest.start_trial_fn(bad)


def test_enterprise_is_unlimited() -> None:
    ent = PLANS["enterprise"].entitlements
    assert all(getattr(ent, k) is None for k in LIMIT_KEYS)


def test_migration_check_lists_match_catalog_and_model() -> None:
    mig = _migration()
    assert tuple(mig.PLAN_CODES) == PLAN_CODES
    assert tuple(mig.STATUSES) == STATUSES
    assert f"interval '{mig.TRIAL_DAYS} days'" in mig.START_TRIAL_FN
    assert tuple(mig._AUDIT_AFTER) == ACTIONS
    assert "plan_change" not in mig._AUDIT_BEFORE
    checks = {
        str(c.name): str(c.sqltext)
        for c in TenantPlanAssignment.__table__.constraints
        if isinstance(c, CheckConstraint)
    }
    assert checks["ck_tenant_plans_plan_code"] == mig._in("plan_code", PLAN_CODES)
    assert checks["ck_tenant_plans_status"] == mig._in("status", STATUSES)


def test_trial_function_cannot_pick_plan_or_duration() -> None:
    fn = _migration().START_TRIAL_FN
    assert "SECURITY DEFINER" in fn
    assert "SET search_path = pg_catalog, public, pg_temp" in fn
    assert "ON CONFLICT (tenant_id) DO NOTHING" in fn
    assert "CREATE FUNCTION platform_start_trial(p_tenant_id uuid)" in fn  # satu argumen saja


# ------------------------------------------------------------------ overrides & status


def test_valid_overrides_apply() -> None:
    base = PLANS["trial"].entitlements
    out = apply_overrides(
        base, {"max_users": 8, "import_max_rows": 0, "modules": ["x"]}, frozenset({"x", "y"})
    )
    assert (out.max_users, out.import_max_rows, out.modules) == (8, 0, frozenset({"x"}))
    assert out.max_companies == base.max_companies
    assert apply_overrides(base, {}, frozenset()) is base


def test_module_override_drops_unknown_and_core_names(caplog: pytest.LogCaptureFixture) -> None:
    base = PLANS["trial"].entitlements
    long_name = "z" * 200
    with caplog.at_level(logging.ERROR, logger="app.core.plans.service"):
        out = apply_overrides(base, {"modules": ["sales", "iam", long_name]}, frozenset({"sales"}))
    assert out.modules == frozenset({"sales"})
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2
    assert any("'iam'" in m for m in messages)
    assert any("z" * 64 in m for m in messages) and not any("z" * 65 in m for m in messages)


@pytest.mark.parametrize("value", [True, -1, 1.5, "10", None, [1], {"a": 1}], ids=lambda v: repr(v))
def test_wrong_typed_override_keeps_catalog_value(
    value: Any, caplog: pytest.LogCaptureFixture
) -> None:
    base = PLANS["trial"].entitlements
    with caplog.at_level(logging.ERROR, logger="app.core.plans.service"):
        out = apply_overrides(base, {"max_users": value, "modules": value}, frozenset())
    assert out == base
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 2


def test_unknown_override_key_is_ignored_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    base = PLANS["trial"].entitlements
    with caplog.at_level(logging.ERROR, logger="app.core.plans.service"):
        out = apply_overrides(base, {"max_userz": 999, "max_users": 6}, frozenset())
        assert apply_overrides(base, ["not", "a", "mapping"], frozenset()) is base
    assert out.max_users == 6 and out == apply_overrides(base, {"max_users": 6}, frozenset())
    assert any("unknown override key" in r.getMessage() for r in caplog.records)
    assert any("not an object" in r.getMessage() for r in caplog.records)


def test_effective_status_expires_trial() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    assert effective_status("trial", now + timedelta(seconds=1), now) == "trial"
    assert effective_status("trial", now, now) == "read_only"
    assert effective_status("trial", None, now) == "read_only"
    assert effective_status("active", now - timedelta(days=1), now) == "active"
    assert effective_status("archived", None, now) == "archived"


# ------------------------------------------------------------------ fail-closed tanpa konteks


class _NoQuerySession:
    """Sesi palsu: setiap query = gagal (tanpa konteks tenant tidak boleh ada SELECT)."""

    def __init__(self) -> None:
        self.info: dict[str, Any] = {}

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no query expected without tenant context")


async def test_no_tenant_context_fails_closed(caplog: pytest.LogCaptureFixture) -> None:
    svc = EntitlementService(_NoQuerySession())  # type: ignore[arg-type]
    assert isinstance(svc, EntitlementsPort)
    with caplog.at_level(logging.ERROR, logger="app.core.plans.service"):
        plan = await svc.current()
    assert plan == FAIL_CLOSED_PLAN and plan.fail_closed
    assert plan.status == "read_only" and plan.limits == EMPTY_ENTITLEMENTS
    assert [await svc.limit(k) for k in LIMIT_KEYS] == [0] * len(LIMIT_KEYS)
    assert await svc.allowed_modules() == frozenset()
    assert any("no tenant context" in r.getMessage() for r in caplog.records)
    with pytest.raises(KeyError):
        await svc.limit("modules")


def test_plan_errors_render_as_problem_details() -> None:
    from starlette.requests import Request

    from app.framework.errors import PlanLimitExceeded, PlanReadOnly, problem_response

    request = Request({"type": "http", "headers": [(b"accept-language", b"en")]})
    limit = problem_response(PlanLimitExceeded("max_users", limit=5, current=5), request)
    assert limit.status_code == 409
    body = json.loads(bytes(limit.body))
    assert body["code"] == "plan.limit_exceeded"
    assert body["details"] == {"key": "max_users", "limit": 5, "current": 5}
    module = PlanLimitExceeded("modules", limit=0, current=0, module="sales")
    assert json.loads(bytes(problem_response(module, request).body))["details"]["module"] == "sales"
    read_only = problem_response(PlanReadOnly("plan.read_only"), request)
    assert read_only.status_code == 403
    assert "details" not in json.loads(bytes(read_only.body))


async def test_overview_returns_modules_sorted(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from app.core.ports.entitlements import TenantPlan
    from app.modules.org.services import OrgUnitCounts
    from app.modules.plans import service as overview

    monkeypatch.setattr(overview, "count_org_units", AsyncMock(return_value=OrgUnitCounts(0, 0, 0)))
    monkeypatch.setattr(overview, "count_active_members", AsyncMock(return_value=0))
    monkeypatch.setattr(overview, "attachment_usage_bytes", AsyncMock(return_value=0))
    limits = replace(PLANS["business"].entitlements, modules=frozenset({"sales", "crm", "pos"}))
    port = AsyncMock()
    port.current.return_value = TenantPlan("business", "active", None, limits)
    result = await overview.PlanOverviewService(
        AsyncMock(), port, pending_ttl_seconds=60
    ).overview()
    assert result.limits.modules == ["crm", "pos", "sales"]


@pytest.mark.parametrize(
    ("perms", "expected"), [({"core.plan.view"}, ["/settings/plan"]), (set(), [])]
)
def test_plan_menu_follows_view_permission(perms: set[str], expected: list[str]) -> None:
    menu = build_menu(module_registry, {"plans"}, perms)
    assert [n.route for n in menu] == expected


async def test_seat_count_includes_invited_but_not_inactive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `invited` belum bisa disimpan (CHECK constraint): periksa filter statement-nya (ADR 0020 §5).
    from unittest.mock import AsyncMock, MagicMock
    from uuid import uuid4

    from app.modules.iam import services as iam

    monkeypatch.setattr(iam, "ensure_tenant_bound", AsyncMock(return_value=uuid4()))
    session = AsyncMock()
    session.execute.return_value = MagicMock()
    await iam.count_active_members(session)
    params = session.execute.await_args.args[0].compile().params
    statuses = [v for v in params.values() if isinstance(v, (list, tuple))]
    assert [sorted(v) for v in statuses] == [["active", "invited"]]
