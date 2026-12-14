"""Free Neon branch slots so CI jobs that need a branch never hit the plan's branch limit.

The Free plan allows 10 branches per project. Vercel's Neon integration creates
`preview/<git-branch>` for every preview deployment and keeps it while the git branch exists, so
previews of merged PRs and of non-feature branches (`agent/lock`, `ops/*`) pile up until
`neon-smoke` and the `db-migrate` backup fail with "branches limit exceeded" (Dec 2026: every open
PR blocked at 10/10).

Rules — only branch names under `preview/` and `ci-` are ever deleted:
1. Stale preview: `preview/<ref>` where <ref> is neither a long-lived branch (develop, main) nor
   the head of an open PR in this repository, created more than --grace-minutes ago (so a branch
   pushed just before its PR is opened keeps its preview). `preview/agent/lock` is always stale.
2. Leftover CI branch: `ci-*` created more than --ci-max-age-minutes ago (neon-smoke deletes its
   own branch; this catches cancelled runs).
3. With --ensure-free N: while fewer than N slots are free, evict the remaining previews (never
   long-lived ones nor --keep), least recently updated first. Vercel recreates a PR's preview
   branch on that PR's next preview deployment.
Never deleted: the default branch, protected branches, branches with child branches, and every
other name (production, vercel-dev, pre-migrate-* backups).

Usage (needs NEON_API_KEY and NEON_PROJECT_ID; reads open PRs of GITHUB_REPOSITORY, with
GITHUB_TOKEN when set):
    python3 scripts/neon_prune_branches.py [--ensure-free 1] [--keep <head-ref>] [--dry-run]
Exit code: 0 = done (a warning is printed when N free slots could not be reached), 1 = error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

NEON_API = "https://console.neon.tech/api/v2"
GITHUB_API = "https://api.github.com"
PREVIEW_PREFIX = "preview/"
CI_PREFIX = "ci-"
LONG_LIVED_REFS = frozenset({"develop", "main"})
NEVER_NEEDED_REFS = frozenset({"agent/lock"})
DEFAULT_LIMIT = 10


@dataclass(frozen=True)
class Branch:
    id: str
    name: str
    parent_id: str | None
    default: bool
    protected: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> Branch:
        created = _parse_time(str(raw["created_at"]))
        updated = raw.get("updated_at")
        return cls(
            id=str(raw["id"]),
            name=str(raw["name"]),
            parent_id=raw.get("parent_id"),
            default=bool(raw.get("default", False)),
            protected=bool(raw.get("protected", False)),
            created_at=created,
            updated_at=_parse_time(str(updated)) if updated else created,
        )


@dataclass(frozen=True)
class Deletion:
    branch: Branch
    reason: str


@dataclass(frozen=True)
class Plan:
    deletions: list[Deletion]
    free_after: int
    shortfall: int  # slots still missing to reach --ensure-free


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def plan_prune(
    branches: Iterable[Branch],
    open_refs: Iterable[str],
    *,
    now: datetime,
    limit: int = DEFAULT_LIMIT,
    ensure_free: int = 0,
    keep: str | None = None,
    grace: timedelta = timedelta(hours=1),
    ci_max_age: timedelta = timedelta(hours=2),
) -> Plan:
    """Decide which branches to delete. Pure: no I/O, so the rules are unit-tested."""
    all_branches = list(branches)
    open_set = set(open_refs)
    parents = {b.parent_id for b in all_branches if b.parent_id}

    deletions: list[Deletion] = []
    evictable: list[Branch] = []
    for b in all_branches:
        if b.default or b.protected or b.id in parents:
            continue
        if b.name.startswith(CI_PREFIX):
            if now - b.created_at > ci_max_age:
                deletions.append(Deletion(b, "leftover CI branch"))
            continue
        if not b.name.startswith(PREVIEW_PREFIX):
            continue
        ref = b.name.removeprefix(PREVIEW_PREFIX)
        if ref in LONG_LIVED_REFS or (keep and ref == keep):
            continue
        if ref in NEVER_NEEDED_REFS:
            deletions.append(Deletion(b, f"{ref} never needs a database"))
        elif ref not in open_set and now - b.created_at > grace:
            deletions.append(Deletion(b, "no open PR for this git branch"))
        else:
            evictable.append(b)

    free = limit - len(all_branches) + len(deletions)
    for b in sorted(evictable, key=lambda x: x.updated_at):
        if free >= ensure_free:
            break
        deletions.append(Deletion(b, "evicted to free a slot (least recently updated preview)"))
        free += 1
    return Plan(deletions, free, max(0, ensure_free - free))


def _request(url: str, *, token: str | None, method: str = "GET") -> Any:
    headers = {"Accept": "application/json", "User-Agent": "erp-saas-neon-prune"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, method=method, headers=headers)  # noqa: S310 - fixed https hosts
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
        body = resp.read()
    return json.loads(body) if body else None


def list_branches(project: str, key: str) -> list[Branch]:
    data = _request(f"{NEON_API}/projects/{project}/branches", token=key)
    return [Branch.from_api(raw) for raw in data["branches"]]


def open_pr_refs(repo: str, token: str | None) -> set[str]:
    refs: set[str] = set()
    page = 1
    while True:
        query = urllib.parse.urlencode({"state": "open", "per_page": 100, "page": page})
        pulls = _request(f"{GITHUB_API}/repos/{repo}/pulls?{query}", token=token)
        for pr in pulls:
            head = pr.get("head") or {}
            if (head.get("repo") or {}).get("full_name") == repo:
                refs.add(str(head["ref"]))
        if len(pulls) < 100:
            return refs
        page += 1


def delete_branch(project: str, key: str, branch_id: str) -> None:
    try:
        _request(f"{NEON_API}/projects/{project}/branches/{branch_id}", token=key, method="DELETE")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:  # already gone
            raise


def wait_until_gone(project: str, key: str, ids: set[str], timeout_s: float = 90) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not ids & {b.id for b in list_branches(project, key)}:
            return
        time.sleep(3)
    print("::warning::Neon branch deletion still in progress after the timeout")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--ensure-free", type=int, default=0, help="free slots required afterwards")
    parser.add_argument("--keep", default="", help="git ref whose preview must not be evicted")
    default_limit = int(os.environ.get("NEON_BRANCH_LIMIT", DEFAULT_LIMIT))
    parser.add_argument("--limit", type=int, default=default_limit)
    parser.add_argument("--grace-minutes", type=int, default=60)
    parser.add_argument("--ci-max-age-minutes", type=int, default=120)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    key = os.environ.get("NEON_API_KEY", "")
    project = os.environ.get("NEON_PROJECT_ID", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not key or not project:
        print("::notice::NEON_API_KEY/NEON_PROJECT_ID not set — skipping Neon branch pruning")
        return 0
    if not repo:
        print("::error::GITHUB_REPOSITORY is required to tell open-PR previews from stale ones")
        return 1

    try:
        branches = list_branches(project, key)
        open_refs = open_pr_refs(repo, os.environ.get("GITHUB_TOKEN") or None)
        plan = plan_prune(
            branches,
            open_refs,
            now=datetime.now(UTC),
            limit=args.limit,
            ensure_free=args.ensure_free,
            keep=args.keep or None,
            grace=timedelta(minutes=args.grace_minutes),
            ci_max_age=timedelta(minutes=args.ci_max_age_minutes),
        )
        print(f"Neon branches: {len(branches)}/{args.limit}; open PRs: {len(open_refs)}")
        for d in plan.deletions:
            print(f"{'would delete' if args.dry_run else 'delete'} {d.branch.name}: {d.reason}")
        if not args.dry_run and plan.deletions:
            for d in plan.deletions:
                delete_branch(project, key, d.branch.id)
            wait_until_gone(project, key, {d.branch.id for d in plan.deletions})
    except (urllib.error.URLError, KeyError, ValueError) as exc:
        print(f"::error::Neon branch pruning failed: {exc}")
        return 1

    print(f"Free slots after pruning: {plan.free_after}/{args.limit}")
    if plan.shortfall:
        print(
            f"::warning::Still {plan.shortfall} Neon branch slot(s) short of --ensure-free "
            f"{args.ensure_free}; only production, vercel-dev, backups or protected branches remain"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
