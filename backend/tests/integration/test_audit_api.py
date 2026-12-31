# ruff: noqa: F811  # fixture pytest diimpor lalu dipakai sebagai parameter
"""HTTP API audit read-only (#9 B, ADR 0010 addendum): izin, filter, kursor, scope company, retensi
paket (#207, ADR 0020 §8)."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.framework.audit.models import ACTIONS
from app.framework.audit.recorder import record_event
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import World, add_member, tenant_headers
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_currency import currency_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_isolation import env, factory, worlds  # noqa: F401
from tests.integration.test_module_enablement import mod_tables  # noqa: F401
from tests.integration.test_numbering import seq_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.isolation.harness import IsoEnv, principal_headers

VIEW = "core.audit.view"
EVENTS = "/api/v1/audit/events"


async def _event(
    env: IsoEnv,
    world: World,
    action: str = "print",
    *,
    entity_type: str = "probe",
    entity_id: UUID | None = None,
    company_id: UUID | None = None,
    when: datetime | None = None,
) -> UUID:
    async with AsyncSession(env.admin) as session:
        with tenant_context(world.tenant_id, user_id=world.owner_id):
            row_id = await record_event(
                session,
                action,
                entity_type=entity_type,
                entity_id=entity_id,
                company_id=company_id,
                changes={"password": "s3cret", "name": "x"} if action == "update" else None,
            )
            if when is not None:
                await session.execute(
                    text("UPDATE audit_log SET occurred_at = :w WHERE id = :i"),
                    {"w": when, "i": row_id},
                )
        await session.commit()
    return row_id


async def _viewer(env: IsoEnv, world: World, **extra: str) -> dict[str, str]:
    return {**await principal_headers(env, world.tenant_id, [VIEW]), **extra}


async def _scoped_viewer(env: IsoEnv, world: World, scopes: list[ScopeSpec]) -> dict[str, str]:
    user_id, email, *_ = await add_member(
        env.admin, world.tenant_id, permissions=[VIEW], scopes=scopes
    )
    return await tenant_headers(env.app, env.client, user_id, email, world.tenant_id)


def _ids(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [i["id"] for i in response.json()["items"]]


async def test_requires_auth_and_permission(env: IsoEnv, worlds: tuple[World, World]) -> None:
    a, _ = worlds
    ent = uuid7()
    for url in (EVENTS, f"/api/v1/audit/records/probe/{ent}"):
        assert (await env.client.get(url)).status_code == 401
        nobody = await principal_headers(env, a.tenant_id, [])
        assert (await env.client.get(url, headers=nobody)).status_code == 403
        assert (await env.client.get(url, headers=await _viewer(env, a))).status_code == 200


async def test_history_and_redacted_item_shape(env: IsoEnv, worlds: tuple[World, World]) -> None:
    a, _ = worlds
    ent = uuid7()
    row = await _event(env, a, "update", entity_id=ent, company_id=a.company_x)
    await _event(env, a, entity_id=uuid7())
    r = await env.client.get(f"/api/v1/audit/records/probe/{ent}", headers=await _viewer(env, a))
    assert _ids(r) == [str(row)]
    item = r.json()["items"][0]
    assert set(item) == {
        "id", "occurred_at", "action", "entity_type", "entity_id", "company_id",
        "actor_user_id", "actor_name", "source", "ip", "user_agent", "changes",
    }  # fmt: skip
    assert item["changes"]["password"] == "[redacted]"
    assert "s3cret" not in r.text and "tenant_id" not in r.text


async def test_actor_name_only_for_members_of_the_tenant(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    a, b = worlds
    own, foreign, system = uuid7(), uuid7(), uuid7()
    await _event(env, a, entity_id=own)
    foreign_row = await _event(env, a, entity_id=foreign)
    system_row = await _event(env, a, entity_id=system)
    async with env.admin.begin() as conn:
        expected = await conn.scalar(
            text("SELECT full_name FROM users WHERE id = :u"), {"u": a.owner_id}
        )
        for actor, row in ((b.owner_id, foreign_row), (None, system_row)):
            await conn.execute(
                text("UPDATE audit_log SET actor_user_id = :u WHERE id = :i"),
                {"u": actor, "i": row},
            )
    headers = await _viewer(env, a)
    names = {}
    for ent in (own, foreign, system):
        for url in (f"/api/v1/audit/records/probe/{ent}", f"{EVENTS}?entity_id={ent}"):
            item = (await env.client.get(url, headers=headers)).json()["items"][0]
            names.setdefault(ent, set()).add(item["actor_name"])
    assert expected
    assert names == {own: {expected}, foreign: {None}, system: {None}}


async def test_filters_action_entity_actor_date(env: IsoEnv, worlds: tuple[World, World]) -> None:
    a, _ = worlds
    ent = uuid7()
    now = datetime.now(UTC)
    old = await _event(
        env, a, "print", entity_type="f1", entity_id=ent, when=now - timedelta(days=3)
    )
    new = await _event(
        env, a, "export", entity_type="f1", entity_id=ent, when=now - timedelta(days=1)
    )
    await _event(env, a, "import", entity_type="f2")
    h = await _viewer(env, a)

    def get(**p: object) -> object:
        return env.client.get(EVENTS, headers=h, params={"entity_type": "f1", **p})  # type: ignore[arg-type]

    assert set(_ids(await get(action=["print", "export"]))) == {str(old), str(new)}  # type: ignore[misc]
    assert _ids(await get(action="export")) == [str(new)]  # type: ignore[misc]
    assert _ids(await get(entity_id=str(ent), action="print")) == [str(old)]  # type: ignore[misc]
    cut = (now - timedelta(days=2)).isoformat()
    assert _ids(await get(date_from=cut)) == [str(new)]  # type: ignore[misc]
    assert _ids(await get(date_to=cut)) == [str(old)]  # type: ignore[misc]
    assert _ids(await get(actor_user_id=str(uuid7()))) == []  # type: ignore[misc]


async def test_pagination_cursor_walks_all_rows_newest_first(
    env: IsoEnv,
    worlds: tuple[World, World],
) -> None:
    a, _ = worlds
    ent = uuid7()
    made = [await _event(env, a, entity_type="pg", entity_id=ent) for _ in range(5)]
    h = await _viewer(env, a)
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(5):
        params: dict[str, object] = {"entity_type": "pg", "limit": 2}
        if cursor:
            params["cursor"] = cursor
        body = (await env.client.get(EVENTS, headers=h, params=params)).json()
        seen += [i["id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == [str(i) for i in reversed(made)]


async def test_invalid_input_is_422(env: IsoEnv, worlds: tuple[World, World]) -> None:
    a, _ = worlds
    h = await _viewer(env, a)
    now = datetime.now(UTC)
    bad: list[dict[str, object]] = [
        {"cursor": "bukan-kursor"},
        {"action": "hack"},
        {"action": ["print", "hack"]},
        {"limit": 0},
        {"limit": 201},
        {"date_from": now.isoformat(), "date_to": now.isoformat()},
        {"date_from": now.isoformat(), "date_to": (now - timedelta(days=1)).isoformat()},
    ]
    for params in bad:
        r = await env.client.get(EVENTS, headers=h, params=params)
        assert r.status_code == 422, params
    r = await env.client.get(f"/api/v1/audit/records/probe/{uuid7()}?cursor=zzz", headers=h)
    assert r.status_code == 422


async def test_cross_tenant_never_leaks(env: IsoEnv, worlds: tuple[World, World]) -> None:
    a, b = worlds
    ent = uuid7()
    row = await _event(env, a, entity_id=ent, company_id=a.company_x)
    hb = await _viewer(env, b)
    r = await env.client.get(f"/api/v1/audit/records/probe/{ent}", headers=hb)
    assert _ids(r) == []
    assert str(row) not in (await env.client.get(EVENTS, headers=hb)).text
    r = await env.client.get(EVENTS, headers=hb, params={"company_id": str(a.company_x)})
    assert _ids(r) == []


async def test_company_scope_fail_closed(env: IsoEnv, worlds: tuple[World, World]) -> None:
    a, _ = worlds
    et = "sc"
    x = await _event(env, a, entity_type=et, company_id=a.company_x)
    y = await _event(env, a, entity_type=et, company_id=a.company_y)
    none = await _event(env, a, entity_type=et, company_id=None)
    p = {"entity_type": et}

    full = await _viewer(env, a)
    assert set(_ids(await env.client.get(EVENTS, headers=full, params=p))) == {
        str(x), str(y), str(none),
    }  # fmt: skip
    active = await _viewer(env, a, **{"X-Company-Id": str(a.company_x)})
    assert _ids(await env.client.get(EVENTS, headers=active, params=p)) == [str(x)]

    only_x = await _scoped_viewer(env, a, [ScopeSpec(a.company_x)])
    assert _ids(await env.client.get(EVENTS, headers=only_x, params=p)) == [str(x)]
    r = await env.client.get(EVENTS, headers=only_x, params={**p, "company_id": str(a.company_y)})
    assert _ids(r) == []
    hist = await env.client.get(f"/api/v1/audit/records/{et}/{uuid7()}", headers=only_x)
    assert _ids(hist) == []

    # Cabang saja: audit tak punya dimensi cabang → fail-closed, tak melihat apa pun.
    branch_only = await _scoped_viewer(env, a, [ScopeSpec(a.company_x, branch_id=a.branch_a)])
    assert _ids(await env.client.get(EVENTS, headers=branch_only, params=p)) == []

    # Company aktif di luar scope penuh → ditolak/kosong, tak pernah bocor.
    r = await env.client.get(EVENTS, headers={**only_x, "X-Company-Id": str(a.company_y)}, params=p)
    assert r.status_code == 403 or _ids(r) == []


async def test_company_history_is_visible_to_holders_of_that_company_only(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    """#287: perubahan pada company dicatat sebagai milik company itu, bukan tanpa company."""
    a, b = worlds
    editor = await principal_headers(
        env, a.tenant_id, ["org.company.view", "org.company.edit", "org.company.create"]
    )
    for company in (a.company_x, a.company_y):
        url = f"/api/v1/org/companies/{company}"
        etag = (await env.client.get(url, headers=editor)).headers["etag"]
        r = await env.client.patch(
            url, headers={**editor, "If-Match": etag}, json={"address": "Jl. Baru"}
        )
        assert r.status_code == 200, r.text

    async def seen(headers: dict[str, str], company: UUID) -> list[tuple[str, str | None]]:
        r = await env.client.get(f"/api/v1/audit/records/companies/{company}", headers=headers)
        assert r.status_code == 200, r.text
        return [(i["action"], i["company_id"]) for i in r.json()["items"]]

    async def listed(headers: dict[str, str], **params: str) -> set[str]:
        r = await env.client.get(
            EVENTS,
            headers=headers,
            params={"entity_type": "companies", "action": "update"} | params,
        )
        assert r.status_code == 200, r.text
        return {i["entity_id"] for i in r.json()["items"]}

    x, y = str(a.company_x), str(a.company_y)
    full = await _viewer(env, a)
    only_x = await _scoped_viewer(env, a, [ScopeSpec(a.company_x)])
    branch_only = await _scoped_viewer(env, a, [ScopeSpec(a.company_x, branch_id=a.branch_a)])
    assert ("update", x) in await seen(full, a.company_x)
    assert ("update", x) in await seen(only_x, a.company_x)
    assert await seen(only_x, a.company_y) == []
    assert await seen(branch_only, a.company_x) == []
    assert await seen(await _viewer(env, b), a.company_x) == []
    assert {x, y} <= await listed(full)
    assert await listed(only_x) == await listed(full, company_id=x) == {x}
    assert await listed(only_x, company_id=y) == await listed(branch_only) == set()

    # Company baru: entri `create`-nya juga sudah bertanda company itu.
    r = await env.client.post(
        "/api/v1/org/companies", headers=editor,
        json={"code": "AUD287", "legal_name": "PT Audit"},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    new = r.json()["id"]
    assert await seen(full, UUID(new)) == [("create", new)]
    assert await seen(only_x, UUID(new)) == []


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
async def test_no_write_methods(method: str, env: IsoEnv, worlds: tuple[World, World]) -> None:
    a, _ = worlds
    h = await _viewer(env, a)
    for url in (EVENTS, f"/api/v1/audit/records/probe/{uuid7()}"):
        r = await env.client.request(method, url, headers=h)
        assert r.status_code == 405


async def test_extreme_dates_nul_entity_type_and_repeated_actions_are_422(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    a, _ = worlds
    h = await _viewer(env, a)
    bad: list[dict[str, object]] = [
        {"date_from": "0001-01-01T00:00:00+14:00", "date_to": "9999-12-31T23:59:59-14:00"},
        {"date_from": "0001-01-01T00:00:00+14:00"},
        {"date_to": "9999-12-31T23:59:59-14:00"},
        {"entity_type": "a\x00b"},
        {"entity_type": "x" * 65},
        {"entity_type": "a b;"},
        {"action": ["print"] * (len(ACTIONS) + 1)},
    ]
    for params in bad:
        r = await env.client.get(EVENTS, headers=h, params=params)
        assert r.status_code == 422, params
    ok = await env.client.get(EVENTS, headers=h, params={"action": ["print"] * len(ACTIONS)})
    assert ok.status_code == 200
    from app.modules.audit.services import encode_cursor

    for ts in (datetime(1, 1, 1, tzinfo=UTC), datetime(9999, 1, 1, tzinfo=UTC)):
        r = await env.client.get(EVENTS, headers=h, params={"cursor": encode_cursor(ts, uuid7())})
        assert r.status_code == 422
    for path in ("a%00b", "x" * 65, "a%20b"):
        r = await env.client.get(f"/api/v1/audit/records/{path}/{uuid7()}", headers=h)
        assert r.status_code == 422, path


async def test_active_company_with_branch_only_scope_is_empty(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    a, _ = worlds
    await _event(env, a, entity_type="bo", company_id=a.company_x)
    h = await _scoped_viewer(env, a, [ScopeSpec(a.company_x, branch_id=a.branch_a)])
    r = await env.client.get(
        EVENTS, headers={**h, "X-Company-Id": str(a.company_x)}, params={"entity_type": "bo"}
    )
    assert _ids(r) == []


# ---------------------------------------------------------------- retensi paket (#207)


async def _plan(
    env: IsoEnv, world: World, code: str, overrides: dict[str, int] | None = None
) -> None:
    async with env.admin.begin() as conn:
        result = await conn.execute(
            text(
                "UPDATE tenant_plans SET plan_code = :c, overrides = CAST(:o AS jsonb) "
                "WHERE tenant_id = :t"
            ),
            {"c": code, "o": json.dumps(overrides or {}), "t": world.tenant_id},
        )
        assert result.rowcount == 1


async def _aged(env: IsoEnv, world: World, entity: UUID, *ages: int) -> list[str]:
    """Satu event per umur (hari) untuk `entity`; baris lama jatuh ke partisi default."""
    now = datetime.now(UTC)
    return [
        str(
            await _event(
                env, world, entity_type="rt", entity_id=entity, when=now - timedelta(days=age)
            )
        )
        for age in ages
    ]


async def _both(env: IsoEnv, headers: dict[str, str], entity: UUID) -> list[str]:
    """Hasil kedua endpoint harus identik; kembalikan id-nya."""
    events = _ids(await env.client.get(EVENTS, headers=headers, params={"entity_type": "rt"}))
    history = _ids(await env.client.get(f"/api/v1/audit/records/rt/{entity}", headers=headers))
    assert events == history
    return events


@pytest.mark.parametrize(
    ("plan", "overrides", "visible"),
    [
        ("trial", None, 1),  # 90 hari
        ("starter", None, 1),  # 180 hari
        ("business", None, 2),  # 365 hari
        ("enterprise", None, 3),  # tanpa batas
        ("trial", {"audit_retention_days": 250}, 2),
        ("enterprise", {"audit_retention_days": 30}, 1),
        ("trial", {"audit_retention_days": 10**9}, 3),
        ("trial", {"audit_retention_days": 0}, 0),
    ],
)
async def test_retention_follows_effective_plan(
    env: IsoEnv,
    worlds: tuple[World, World],
    plan: str,
    overrides: dict[str, int] | None,
    visible: int,
) -> None:
    a, _ = worlds
    ent = uuid7()
    rows = await _aged(env, a, ent, 1, 200, 500)
    await _plan(env, a, plan, overrides)
    assert await _both(env, await _viewer(env, a), ent) == rows[:visible]


async def test_retention_cannot_be_bypassed_by_date_from_or_cursor(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    from app.modules.audit.services import encode_cursor

    a, _ = worlds
    ent = uuid7()
    recent, _old = await _aged(env, a, ent, 1, 200)
    await _plan(env, a, "trial")  # 90 hari; fixture dunia memakai paket tanpa batas
    h = await _viewer(env, a)
    ancient = (datetime.now(UTC) - timedelta(days=4000)).isoformat()
    base = {"entity_type": "rt", "date_from": ancient}
    assert _ids(await env.client.get(EVENTS, headers=h, params=base)) == [recent]
    past_window = (datetime.now(UTC) - timedelta(days=100)).isoformat()
    r = await env.client.get(EVENTS, headers=h, params={**base, "date_to": past_window})
    assert _ids(r) == []
    # Kursor hanya batas atas: kursor rakitan di luar jendela retensi tak membuka apa pun.
    cursor = encode_cursor(datetime.now(UTC) - timedelta(days=150), uuid7())
    for url in (f"{EVENTS}?entity_type=rt", f"/api/v1/audit/records/rt/{ent}?limit=50"):
        assert _ids(await env.client.get(f"{url}&cursor={cursor}", headers=h)) == []
    # Halaman terakhir di dalam jendela tidak menawarkan kursor ke baris lama.
    r = await env.client.get(EVENTS, headers=h, params={**base, "limit": 1})
    assert r.json()["next_cursor"] is None


async def test_retention_fail_closed_plan_sees_nothing(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    a, _ = worlds
    ent = uuid7()
    rows = await _aged(env, a, ent, 0, 1)
    h = await _viewer(env, a)
    assert await _both(env, h, ent) == rows  # kontrol positif: terlihat selama paket ada
    async with env.admin.begin() as conn:
        await conn.execute(
            text("DELETE FROM tenant_plans WHERE tenant_id = :t"), {"t": a.tenant_id}
        )
    assert await _both(env, h, ent) == []
