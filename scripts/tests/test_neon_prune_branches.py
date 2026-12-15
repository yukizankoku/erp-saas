import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from neon_prune_branches import Branch, plan_prune

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
PROD = "br-production"


def br(
    name: str,
    *,
    age_h: float = 48,
    updated_h: float | None = None,
    parent: str | None = PROD,
    default: bool = False,
    protected: bool = False,
    bid: str | None = None,
) -> Branch:
    return Branch(
        id=bid or f"br-{name}",
        name=name,
        parent_id=parent,
        default=default,
        protected=protected,
        created_at=NOW - timedelta(hours=age_h),
        updated_at=NOW - timedelta(hours=updated_h if updated_h is not None else age_h),
    )


def production() -> Branch:
    return br("production", parent=None, default=True, bid=PROD)


def deleted(branches: list[Branch], open_refs: set[str]) -> list[str]:
    return [d.branch.name for d in plan_prune(branches, open_refs, now=NOW).deletions]


def test_dec_14_state_frees_the_two_stale_previews_without_eviction() -> None:
    open_refs = {
        "feat/3-tenant-di-token",
        "feat/11-recycle-bin",
        "feat/14-dynamic-fields",
        "feat/18-mata-uang-kurs",
        "feat/8-menu-api",
    }
    branches = [
        production(),
        br("vercel-dev"),
        br("preview/develop"),
        br("preview/agent/lock", updated_h=0.1),
        br("preview/feat/59-resend-mailer-outbox"),
        *(br(f"preview/{r}") for r in sorted(open_refs)),
    ]
    plan = plan_prune(branches, open_refs, now=NOW, ensure_free=1)
    assert sorted(d.branch.name for d in plan.deletions) == [
        "preview/agent/lock",
        "preview/feat/59-resend-mailer-outbox",
    ]
    assert plan.free_after == 2 and plan.shortfall == 0


def test_open_pr_previews_kept_when_no_slot_is_required() -> None:
    branches = [production(), br("preview/feat/1-a"), br("preview/feat/2-b")]
    assert deleted(branches, {"feat/1-a", "feat/2-b"}) == []


def test_non_preview_and_long_lived_branches_are_never_deleted() -> None:
    branches = [
        production(),
        br("vercel-dev"),
        br("pre-migrate-20261204-0610-648f68e"),
        br("preview/develop"),
        br("preview/main"),
        br("dev-local"),
    ]
    plan = plan_prune(branches, set(), now=NOW, limit=6, ensure_free=5)
    assert plan.deletions == []
    assert plan.shortfall == 5


def test_agent_lock_preview_is_deleted_even_when_fresh() -> None:
    assert deleted([production(), br("preview/agent/lock", age_h=0.1)], set()) == [
        "preview/agent/lock"
    ]


def test_fresh_preview_without_pr_survives_grace_period() -> None:
    branches = [
        production(),
        br("preview/feat/9-new", age_h=0.5),
        br("preview/feat/8-old", age_h=3),
    ]
    assert deleted(branches, set()) == ["preview/feat/8-old"]


def test_ci_leftovers_deleted_only_after_max_age() -> None:
    branches = [production(), br("ci-111-1", age_h=3), br("ci-222-1", age_h=0.5)]
    assert deleted(branches, set()) == ["ci-111-1"]


def test_branches_with_children_protected_or_default_are_kept() -> None:
    branches = [
        production(),
        br("preview/feat/1-parent", bid="br-p"),
        br("ci-1-1", parent="br-p", age_h=0.1),
        br("preview/feat/2-protected", protected=True),
    ]
    assert deleted(branches, set()) == []


def test_eviction_frees_least_recently_updated_open_pr_preview_first() -> None:
    branches = [
        production(),
        br("preview/feat/1-a", updated_h=1),
        br("preview/feat/2-b", updated_h=30),
        br("preview/feat/3-c", updated_h=5),
    ]
    plan = plan_prune(
        branches, {"feat/1-a", "feat/2-b", "feat/3-c"}, now=NOW, limit=4, ensure_free=2
    )
    assert [d.branch.name for d in plan.deletions] == ["preview/feat/2-b", "preview/feat/3-c"]
    assert plan.free_after == 2 and plan.shortfall == 0


def test_eviction_skips_kept_ref_and_reports_shortfall() -> None:
    branches = [production(), br("vercel-dev"), br("preview/feat/1-a"), br("preview/develop")]
    plan = plan_prune(branches, {"feat/1-a"}, now=NOW, limit=4, ensure_free=1, keep="feat/1-a")
    assert plan.deletions == []
    assert plan.free_after == 0 and plan.shortfall == 1


def test_stale_previews_go_before_any_eviction() -> None:
    branches = [
        production(),
        br("preview/feat/1-open", updated_h=100),
        br("preview/feat/2-merged", updated_h=1),
    ]
    plan = plan_prune(branches, {"feat/1-open"}, now=NOW, limit=3, ensure_free=1)
    assert [d.branch.name for d in plan.deletions] == ["preview/feat/2-merged"]


def test_branch_from_api_parses_neon_payload() -> None:
    b = Branch.from_api(
        {
            "id": "br-aged-lake-bi0oyhye",
            "name": "preview/develop",
            "parent_id": "br-floral-feather-bi6326jq",
            "default": False,
            "protected": False,
            "created_at": "2026-11-25T10:36:00Z",
            "updated_at": "2026-12-14T00:11:00Z",
        }
    )
    assert b.created_at == datetime(2026, 11, 25, 10, 36, tzinfo=UTC)
    assert b.updated_at == datetime(2026, 12, 14, 0, 11, tzinfo=UTC)
