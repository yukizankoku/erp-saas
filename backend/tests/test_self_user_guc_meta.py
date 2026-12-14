"""Meta-test: GUC `app.self_user_id` (ADR 0008 §4) hanya di fungsi penemuan tenant + migrasi."""

from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
GUC = "app.self_user_id"
ALLOWED = {
    "app/modules/iam/tenant_access.py",
    "migrations/versions/20261204_0008_tenant_in_token.py",
}


def test_self_user_guc_only_in_discovery_function_and_migration() -> None:
    found = {
        str(path.relative_to(BACKEND))
        for root in ("app", "migrations")
        for path in (BACKEND / root).rglob("*.py")
        if GUC in path.read_text(encoding="utf-8")
    }
    assert found == ALLOWED


def test_guc_is_set_by_exactly_one_set_config_call() -> None:
    source = (BACKEND / "app/modules/iam/tenant_access.py").read_text(encoding="utf-8")
    assert source.count("set_config('app.self_user_id'") == 1
