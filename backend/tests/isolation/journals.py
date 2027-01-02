"""Spesifikasi isolasi jurnal manual dan pemetaan peran akun (#425). Tiap seed memakai perusahaan
baru berbagan akun dan berseri nomor."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.modules.accounting.account_service import AccountService
from app.modules.accounting.journal_schemas import JournalCreate
from app.modules.accounting.manual_journal_service import ManualJournalService
from app.modules.numbering.schemas import SeriesCreate
from app.modules.numbering.service import NumberingService
from app.modules.org.schemas import CompanyCreate
from app.modules.org.services import CompanyService
from tests.isolation.harness import Call, IsolationSpec, RouteKey, SeedEnv

API = "/api/v1/accounting"
DAY = date(2026, 12, 15)
V1 = {"If-Match": '"1"'}


@dataclass
class Seeded:
    company: UUID
    accounts: dict[str, str]
    journal: UUID | None = None


async def _seed(env: SeedEnv, journal: Literal["none", "draft", "posted"]) -> Seeded:
    async with env.factory() as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id, scope=DataScope(all=True)):
            code = f"J{(await _count(session)):05d}"
            company = await CompanyService(session).create(
                CompanyCreate(code=code, legal_name=code)
            )
            await AccountService(session).install_template(company.id, "service", "id")
            series = SeriesCreate(
                company_id=company.id,
                doc_type="accounting.journal",
                pattern="JU/{SEQ:4}",
                reset_period="never",
            )
            await NumberingService(session).create_series(series)
            rows = await session.execute(
                text("SELECT code, id FROM accounting_accounts WHERE company_id = :c"),
                {"c": company.id},
            )
            seeded = Seeded(company.id, {row.code: str(row.id) for row in rows})
            if journal != "none":
                service = ManualJournalService(session)
                record = await service.create(JournalCreate.model_validate(_body(seeded)))
                if journal == "posted":
                    await service.posting.post_draft(record.id, expected_version=record.version)
                seeded.journal = record.id
            await session.commit()
            return seeded


async def _count(session: AsyncSession) -> int:
    return int(await session.scalar(text("SELECT count(*) FROM companies")) or 0)


def _body(seeded: Seeded) -> dict[str, Any]:
    return {
        "company_id": str(seeded.company),
        "entry_date": str(DAY),
        "lines": [
            {"account_id": seeded.accounts["1110"], "debit": "10"},
            {"account_id": seeded.accounts["4100"], "credit": "10"},
        ],
    }


async def _rows(env: SeedEnv, sql: str, **values: Any) -> int:
    async with env.admin.connect() as conn:
        return int(await conn.scalar(text(sql), values) or 0)


def _line(seeded: Seeded) -> list[dict[str, str]]:
    return [{"account_id": seeded.accounts["1110"], "debit": "10"}]


async def _foreign_line(env_a: SeedEnv, env_b: SeedEnv, own: Seeded) -> list[dict[str, str]]:
    """Akun tenant A; untuk kontrol (`foreign(a, a)`) akun perusahaan pemanggil sendiri."""
    return _line(own if env_a is env_b else await _seed(env_a, "none"))


async def _posted_foreign(env_a: SeedEnv, env_b: SeedEnv) -> Call:
    """Satu-satunya kolom rujukan baris: `account_id`."""
    own = await _seed(env_b, "none")
    body = _body(own) | {"lines": await _foreign_line(env_a, env_b, own)}
    return Call("POST", f"{API}/journals", json=body)


async def _patched_foreign(env_a: SeedEnv, env_b: SeedEnv) -> Call:
    own = await _seed(env_b, "draft")
    body = {"lines": await _foreign_line(env_a, env_b, own)}
    return Call("PATCH", f"{API}/journals/{own.journal}", json=body, headers=V1)


def _journal_spec(
    method: str, suffix: str = "", *, state: Literal["draft", "posted"] = "draft", **call: Any
) -> IsolationSpec:
    made: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        seeded = await _seed(env, state)
        assert seeded.journal is not None
        made.append(seeded.journal)
        return Call(method, f"{API}/journals/{seeded.journal}{suffix}", **call)

    async def intact(env: SeedEnv) -> bool:
        """Jurnal tidak berubah, dan tidak punya jurnal balik."""
        sql = (
            "SELECT count(*) FROM accounting_journals j WHERE j.id = :i AND j.deleted_at IS NULL "
            "AND j.version = :v AND j.status = :s AND NOT EXISTS "
            "(SELECT 1 FROM accounting_journals r WHERE r.reversal_of_id = j.id)"
        )
        version = 2 if state == "posted" else 1
        return await _rows(env, sql, i=made[-1], v=version, s=state) == 1

    return IsolationSpec(seed=seed, intact=None if method == "GET" else intact)


def _list_spec() -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        seeded = await _seed(env, "draft")
        return Call("GET", f"{API}/journals", ids=(str(seeded.journal),))

    return IsolationSpec(seed=seed, cross_tenant="empty")


def _written_spec(
    make: Callable[[Seeded], Call], table: str, *, read_only: bool = False
) -> IsolationSpec:
    companies: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        seeded = await _seed(env, "none")
        companies.append(seeded.company)
        return make(seeded)

    async def intact(env: SeedEnv) -> bool:
        sql = f"SELECT count(*) FROM {table} WHERE company_id = :c"  # noqa: S608
        return await _rows(env, sql, c=companies[-1]) == 0

    check: Callable[[SeedEnv], Awaitable[bool]] | None = None if read_only else intact
    return IsolationSpec(seed=seed, intact=check)


def journal_specs() -> dict[RouteKey, IsolationSpec]:
    item = f"{API}/journals/{{journal_id}}"
    return {
        ("GET", f"{API}/journals"): _list_spec(),
        ("POST", f"{API}/journals"): replace(
            _written_spec(
                lambda s: Call("POST", f"{API}/journals", json=_body(s)), "accounting_journals"
            ),
            foreign=_posted_foreign,
        ),
        ("GET", item): _journal_spec("GET"),
        ("PATCH", item): replace(
            _journal_spec("PATCH", json={"memo": "Diubah"}, headers=V1), foreign=_patched_foreign
        ),
        ("DELETE", item): _journal_spec("DELETE", headers=V1),
        ("POST", f"{item}/post"): _journal_spec("POST", "/post", headers=V1),
        ("POST", f"{item}/reverse"): _journal_spec(
            "POST", "/reverse", state="posted", json={"on": str(DAY), "reason": "Koreksi"}
        ),
        ("GET", f"{API}/account-roles"): _written_spec(
            lambda s: Call("GET", f"{API}/account-roles", params={"company_id": str(s.company)}),
            "accounting_account_roles",
            read_only=True,
        ),
        ("PUT", f"{API}/account-roles/{{role}}"): _written_spec(
            lambda s: Call(
                "PUT",
                f"{API}/account-roles/sales",
                json={"company_id": str(s.company), "account_id": s.accounts["4100"]},
            ),
            "accounting_account_roles",
        ),
    }
