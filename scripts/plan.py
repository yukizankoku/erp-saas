"""Platform CLI for tenant plans (`tenant_plans`, ADR 0020). Needs OWNER database credentials.

Credentials come only from the environment, like Alembic: DATABASE_URL_UNPOOLED, then
DATABASE_URL_DIRECT, then DATABASE_URL (`.env` files are not read). Write commands are a dry run
unless --apply is given. Runbook: docs/runbooks/tenant-plan.md.

Usage (from the repository root):
    uv run --project backend python scripts/plan.py show <tenant>
    uv run --project backend python scripts/plan.py assign <tenant> --plan CODE --status STATUS \
        [--trial-ends-at ISO] --operator NAME [--apply]
    uv run --project backend python scripts/plan.py override <tenant> [--set key=int ...] \
        [--unset key ...] --operator NAME [--apply]
    uv run --project backend python scripts/plan.py lifecycle [--apply]
Exit code: 0 = done, 1 = rejected or failed, 2 = bad command line.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.adapters.pg_jobs import PostgresJobQueue
from app.core.db import engine_options, to_async_url
from app.core.migration_target import describe_target, select_migration_target
from app.modules.plans import admin, lifecycle


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="plan.py", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("show", "assign", "override"):
        sub = commands.add_parser(name, allow_abbrev=False)
        sub.add_argument("tenant", help="tenant slug or UUID")
        if name == "show":
            continue
        sub.add_argument("--operator", required=True, help="your name, recorded in the audit log")
        sub.add_argument("--apply", action="store_true", help="write (default: dry run)")
        if name == "assign":
            sub.add_argument("--plan", required=True)
            sub.add_argument("--status", required=True)
            sub.add_argument("--trial-ends-at")
        else:
            sub.add_argument("--set", nargs="+", action="extend", default=[], metavar="KEY=INT")
            sub.add_argument("--unset", nargs="+", action="extend", default=[], metavar="KEY")
    cycle = commands.add_parser("lifecycle", allow_abbrev=False)
    cycle.add_argument("--apply", action="store_true", help="write (default: dry run)")
    return parser


def _dump(state: admin.PlanState | None) -> str:
    if state is None:
        return "no plan row (fail-closed: read_only, all limits 0)"
    return json.dumps(state.as_dict(), sort_keys=True)


def _tenant_line(tenant: admin.TenantRef) -> str:
    # slug/name come from the tenant: JSON escaping keeps control characters off the terminal.
    return f"tenant: {tenant.id} slug={json.dumps(tenant.slug)} name={json.dumps(tenant.name)}"


def _print_change(change: admin.Change) -> None:
    print(_tenant_line(change.tenant))
    print(f"before: {_dump(change.before)}")
    print(f"after:  {_dump(change.after)}")
    if not change.changed:
        print("no change: nothing written")
    elif change.applied:
        print("applied")
    else:
        print("dry run: nothing written (use --apply)")


def _print_lifecycle(result: lifecycle.LifecycleResult, applied: bool) -> None:
    # Ids only (no slug/name): this output may end up in the log of a scheduled run.
    for change in result.changes:
        before = change.before.status if change.before else None
        print(f"tenant {change.tenant.id}: {before} -> {change.after.status}")
    for tenant_id, days in result.reminders:
        print(f"reminder H-{days}: tenant {tenant_id}")
    verb = "done" if applied else "dry run, nothing written (use --apply)"
    print(
        f"lifecycle {verb}: {len(result.changes)} changed, {len(result.reminders)} reminders, "
        f"{len(result.failed)} failed"
    )


async def run(args: argparse.Namespace, url: str, committed: list[bool]) -> None:
    engine = create_async_engine(to_async_url(url), **engine_options(0))
    try:
        async with engine.connect() as conn:
            live = (await conn.execute(text("SELECT current_database(), current_user"))).one()
        # describe_target never returns the password; the live values show where we really are.
        print(
            f"database: {describe_target(url)} (current_database={live[0]} current_user={live[1]})",
            file=sys.stderr,
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        if args.command == "show":
            tenant, state = await admin.show(factory, args.tenant)
            print(_tenant_line(tenant))
            print(_dump(state))
            return
        if args.command == "lifecycle":
            result = await lifecycle.run_lifecycle(
                factory, PostgresJobQueue(factory), apply=args.apply
            )
            committed.extend(change.applied for change in result.changes)
            _print_lifecycle(result, args.apply)
            sys.stdout.flush()
            if result.failed:
                failed = ", ".join(str(t) for t in result.failed)
                raise admin.PlanAdminError(f"lifecycle failed for: {failed}")
            return
        if args.command == "assign":
            ends = args.trial_ends_at
            change = await admin.assign(
                factory,
                args.tenant,
                operator=args.operator,
                plan_code=args.plan,
                status=args.status,
                trial_ends_at=None if ends is None else admin.parse_trial_end(ends),
                apply=args.apply,
            )
        else:
            change = await admin.override(
                factory,
                args.tenant,
                operator=args.operator,
                sets=args.set,
                unsets=args.unset,
                apply=args.apply,
            )
        committed.append(change.applied)
        _print_change(change)
        sys.stdout.flush()
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        url = select_migration_target(os.environ, {}).url
    except RuntimeError:
        print(
            "error: set DATABASE_URL_UNPOOLED, DATABASE_URL_DIRECT or DATABASE_URL",
            file=sys.stderr,
        )
        return 1
    committed: list[bool] = []
    try:
        asyncio.run(run(args, url, committed))
    except admin.PlanAdminError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        if any(committed):
            print(
                f"error: the change WAS COMMITTED, but reporting it failed ({type(exc).__name__});"
                " check with 'show'",
                file=sys.stderr,
            )
            return 1
        # Driver messages can carry connection details: report the class (and SQLSTATE) only.
        state = getattr(exc.orig, "sqlstate", None) if isinstance(exc, DBAPIError) else None
        suffix = f", SQLSTATE {state}" if state else ""
        print(f"error: database operation failed ({type(exc).__name__}{suffix})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
