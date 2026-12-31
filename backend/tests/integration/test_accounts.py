# ruff: noqa: F811
"""Bagan akun: susunan bertingkat, template, dan perubahan bersamaan (#424, ACC-01)."""

import asyncio
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.tenancy.context import DataScope, tenant_context
from app.framework.errors import AccountsAlreadyExist, RecordFieldInvalid
from app.modules.accounting.account_service import MAX_LEVELS, AccountService
from app.modules.accounting.account_templates import TEMPLATES
from app.modules.accounting.generated.schemas import AccountCreate, AccountUpdate
from app.modules.iam.services import ScopeSpec
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_custom_fields import cf_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_custom_fields_api import _code, _member, _owner, factory  # noqa: F401
from tests.integration.test_products import _invalid, _marked
from tests.isolation.generated import enable_generated_modules

API = "/api/v1/accounting"


@pytest.fixture
async def ready(admin_engine: AsyncEngine, app: Any, world: World, att_tables: None) -> None:
    await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)


class Chart:
    """Pemanggil ringkas untuk akun satu perusahaan."""

    def __init__(self, client: httpx.AsyncClient, headers: dict[str, str], company: UUID) -> None:
        self.client, self.headers, self.company = client, headers, company

    async def post(self, code: str, kind: str = "expense", **values: Any) -> httpx.Response:
        body = {"company_id": str(self.company), "code": code, "name": code, "account_type": kind}
        return await self.client.post(f"{API}/accounts", headers=self.headers, json=body | values)

    async def add(self, code: str, kind: str = "expense", **values: Any) -> dict[str, Any]:
        r = await self.post(code, kind, **values)
        assert r.status_code == 201, r.text
        return dict(r.json())

    async def patch(self, row: dict[str, Any], **values: Any) -> httpx.Response:
        headers = self.headers | {"If-Match": f'"{row["version"]}"'}
        return await self.client.patch(f"{API}/accounts/{row['id']}", headers=headers, json=values)

    async def remove(self, row: dict[str, Any]) -> httpx.Response:
        headers = self.headers | {"If-Match": f'"{row["version"]}"'}
        return await self.client.delete(f"{API}/accounts/{row['id']}", headers=headers)


async def test_the_chart_of_accounts_stays_a_tree(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None
) -> None:
    chart = Chart(client, await _owner(app, client, admin_engine, world), world.company_x)
    root = await chart.add("6000", is_group=True)
    rent = await chart.add("6100", "other_expense", parent_id=root["id"])  # masih satu kelompok

    wrong = {"parent_id": rent["id"]}
    not_group = _invalid("parent_id", "accounting.parent_not_group")
    assert _marked(await chart.post("6110", **wrong)) == not_group
    other = _invalid("parent_id", "accounting.parent_other_class")
    assert _marked(await chart.post("4100", "revenue", parent_id=root["id"])) == other
    loop = _invalid("parent_id", "accounting.parent_loop")
    assert _marked(await chart.patch(root, parent_id=root["id"])) == loop

    # Akun yang punya anak tetap kelompok, dengan kelompok jenis yang sama.
    in_use = _invalid("is_group", "accounting.group_has_children")
    assert _marked(await chart.patch(root, is_group=False)) == in_use
    kind = _invalid("account_type", "accounting.children_other_class")
    assert _marked(await chart.patch(root, account_type="revenue")) == kind
    assert _code(await chart.remove(root)) == (409, "record.in_use")
    # Anak di Recycle Bin tetap dihitung: ia bisa dipulihkan ke bawah induk ini.
    assert (await chart.remove(rent)).status_code == 204
    assert _marked(await chart.patch(root, is_group=False)) == in_use
    restored = await client.post(
        f"/api/v1/recycle-bin/accounting_accounts/{rent['id']}/restore", headers=chart.headers
    )
    assert restored.status_code == 200, restored.text

    # Paling dalam MAX_LEVELS tingkat, juga saat memindahkan cabang yang sudah punya isi.
    parent = root
    for level in range(2, MAX_LEVELS + 1):
        parent = await chart.add(f"L{level}", is_group=True, parent_id=parent["id"])
    deep = _invalid("parent_id", "accounting.too_many_levels")
    assert _marked(await chart.post("X", parent_id=parent["id"])) == deep
    top = await chart.add("TOP", is_group=True)
    assert _marked(await chart.patch(root, parent_id=top["id"])) == deep
    assert _marked(await chart.patch(root, parent_id=parent["id"])) == deep

    # Akun perusahaan lain bukan induk yang sah.
    elsewhere = Chart(client, chart.headers, world.company_y)
    foreign = await elsewhere.add("6000", is_group=True)
    assert _code(await chart.post("Z", parent_id=foreign["id"])) == (
        422,
        "record.reference_invalid",
    )


async def test_two_moves_at_once_never_make_a_loop(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, ready: None,
) -> None:  # fmt: skip
    chart = Chart(client, await _owner(app, client, admin_engine, world), world.company_x)
    one, two = [UUID((await chart.add(code, is_group=True))["id"]) for code in ("A", "B")]

    async def move(session: AsyncSession, account: UUID, parent: UUID) -> None:
        data = AccountUpdate.model_validate({"parent_id": parent})
        await AccountService(session).update(account, data, expected_version=1)

    with tenant_context(world.tenant_id, scope=DataScope(all=True)):
        async with factory() as a, factory() as b:
            await move(a, one, two)
            waiting = asyncio.create_task(move(b, two, one))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await a.commit()
            with pytest.raises(RecordFieldInvalid) as caught:
                await waiting
            await b.rollback()
    assert caught.value.reason == "accounting.parent_loop"


async def test_a_template_fills_an_empty_company_once(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, ready: None
) -> None:
    owner = await _owner(app, client, admin_engine, world)
    url = f"{API}/account-templates"

    async def install(headers: dict[str, str], company: UUID, key: str) -> httpx.Response:
        body = {"company_id": str(company), "template": key}
        return await client.post(url, headers=headers, json=body)

    made = await install(owner, world.company_x, "trade")
    assert (made.status_code, made.json()) == (201, {"created": len(TEMPLATES["trade"])})
    again = await install(owner, world.company_x, "service")
    assert _code(again) == (409, "accounting.accounts_exist")
    listed = await client.get(
        f"{API}/accounts", headers=owner,
        params={"company_id": str(world.company_x), "page_size": 200},
    )  # fmt: skip
    rows = {r["code"]: r for r in listed.json()["items"]}
    assert len(rows) == len(TEMPLATES["trade"])
    assert (rows["1150"]["name"], rows["1150"]["parent_id"]) == (
        "Persediaan barang dagang", rows["1100"]["id"],
    )  # fmt: skip
    # Bebas diubah sesudahnya, dan perusahaan lain bisa memakai template dan bahasa lain.
    chart = Chart(client, owner, world.company_x)
    assert (await chart.patch(rows["6200"], name="Sewa toko")).status_code == 200
    assert (await chart.remove(rows["6300"])).status_code == 204
    english = await install(owner | {"Accept-Language": "en"}, world.company_y, "service")
    assert english.status_code == 201, english.text

    # Izin tambah akun dan cakupan perusahaan sama dengan menambah akun satu per satu.
    viewer = await _member(app, client, admin_engine, world, ["accounting.account.view"])
    assert (await install(viewer, world.company_x, "trade")).status_code == 403
    codes = ["accounting.account.view", "accounting.account.create"]
    near = await _member(
        app, client, admin_engine, world, codes, [ScopeSpec(company_id=world.company_x)]
    )
    assert (await install(near, world.company_y, "trade")).status_code == 403
    assert (await install(owner, world.company_x, "other")).status_code == 422


async def test_new_accounts_do_not_wait_for_each_other_but_a_template_does(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    factory: Factory, ready: None,
) -> None:  # fmt: skip
    """Impor akun yang panjang tidak menahan orang lain, dan template tidak menyusul di atasnya."""
    company = world.company_x

    def account(code: str) -> AccountCreate:
        return AccountCreate(company_id=company, code=code, name=code, account_type="cash_bank")

    with tenant_context(world.tenant_id, user_id=world.owner_id, scope=DataScope(all=True)):
        async with factory() as importing, factory() as other, factory() as template:
            await AccountService(importing).create(account("1100"))  # belum di-commit
            async with asyncio.timeout(1):
                await AccountService(other).create(account("9000"))
            await other.rollback()
            installing = asyncio.create_task(
                AccountService(template).install_template(company, "trade", "id")
            )
            await asyncio.sleep(0.3)
            assert not installing.done()
            await importing.commit()
            with pytest.raises(AccountsAlreadyExist):
                await installing
