# ruff: noqa: F811
"""Foto profil (#65): kelola foto sendiri dan lihat foto member, pada PostgreSQL nyata."""

import asyncio
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.auth import controllers
from app.modules.auth.photos import MAX_PHOTO_BYTES, clean_photo
from app.modules.auth.services import PHOTO_PER_USER
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import World, add_member, add_photo, tenant_headers
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import (  # noqa: F401
    app,
    client,
    factory,
    iam_tables,
    world,
)
from tests.integration.test_org import org_tables  # noqa: F401
from tests.photo_samples import BASELINE, GPS, PROGRESSIVE, with_metadata

ME = "/api/v1/auth/me"
PHOTO = f"{ME}/photo"
MEMBERS = "/api/v1/iam/members"
Headers = dict[str, str]


async def _login(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, tenant_id: UUID, **member: Any
) -> tuple[Headers, UUID, UUID]:
    """(headers, user_id, membership_id)"""
    user_id, email, member_id, _ = await add_member(admin, tenant_id, **member)
    return await tenant_headers(app, client, user_id, email, tenant_id), user_id, member_id


async def _rows(admin: AsyncEngine, sql: str, user_id: UUID) -> list[Any]:
    async with admin.connect() as conn:
        return list((await conn.execute(text(sql), {"u": user_id})).all())


async def test_set_replace_and_remove_own_photo(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    headers, user_id, _ = await _login(app, client, admin_engine, world.tenant_id)
    other, *_ = await _login(app, client, admin_engine, world.tenant_id)
    assert (await client.get(ME, headers=headers)).json()["photo_updated_at"] is None
    missing = await client.get(PHOTO, headers=headers)
    assert missing.status_code == 404 and missing.json()["code"] == "auth.photo_not_found"

    first = await client.put(PHOTO, headers=headers, content=with_metadata(BASELINE))
    assert first.status_code == 200, first.text
    assert first.json()["id"] == str(user_id) and first.json()["photo_updated_at"]
    got = await client.get(PHOTO, headers=headers)
    assert got.content == clean_photo(BASELINE) and GPS not in got.content
    assert got.headers["content-type"] == "image/jpeg"
    assert got.headers["cache-control"] == "private, no-store"
    assert got.headers["x-content-type-options"] == "nosniff"

    second = await client.put(PHOTO, headers=headers, content=PROGRESSIVE)
    assert second.json()["photo_updated_at"] > first.json()["photo_updated_at"]
    assert (await client.get(PHOTO, headers=headers)).content == clean_photo(PROGRESSIVE)
    assert (await client.get(PHOTO, headers=other)).status_code == 404  # user lain tak tersentuh

    for _ in range(2):  # idempoten
        gone = await client.delete(PHOTO, headers=headers)
        assert gone.status_code == 200 and gone.json()["photo_updated_at"] is None
    assert (await client.get(PHOTO, headers=headers)).status_code == 404
    # Benar-benar terhapus, dan log keamanan hanya memuat nama field.
    assert not await _rows(admin_engine, "SELECT 1 FROM user_photos WHERE user_id = :u", user_id)
    events = await _rows(
        admin_engine,
        "SELECT details FROM security_events WHERE user_id = :u AND event_type = 'profile_updated'",
        user_id,
    )
    assert [e.details for e in events] == [{"fields": ["photo"]}] * 3


async def test_rejected_uploads_change_nothing(
    app: Any,
    client: httpx.AsyncClient,
    world: World,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, *_ = await _login(app, client, admin_engine, world.tenant_id)
    saved = (await client.put(PHOTO, headers=headers, content=BASELINE)).json()
    png = await client.put(PHOTO, headers=headers, content=b"\x89PNG\r\n\x1a\n")
    assert png.status_code == 422 and png.json()["code"] == "auth.photo_invalid"
    big = await client.put(PHOTO, headers=headers, content=BASELINE + bytes(MAX_PHOTO_BYTES))
    assert big.status_code == 413 and big.json()["code"] == "auth.photo_too_large"

    async def slow() -> Any:
        yield BASELINE[:10]
        await asyncio.sleep(5)

    monkeypatch.setattr(controllers, "PHOTO_UPLOAD_SECONDS", 0.05)
    cut = await client.put(PHOTO, headers=headers, content=slow())
    assert cut.status_code == 422
    assert (await client.get(ME, headers=headers)).json() == saved
    assert (await client.get(PHOTO, headers=headers)).content == clean_photo(BASELINE)
    for method in ("GET", "PUT", "DELETE"):
        assert (await client.request(method, PHOTO, content=BASELINE)).status_code == 401


async def test_session_revoked_during_upload_changes_nothing(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    headers, user_id, _ = await _login(app, client, admin_engine, world.tenant_id)

    async def body() -> Any:
        yield BASELINE[:10]
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE auth_sessions SET revoked_at = now(), revoked_reason = 'revoked' "
                    "WHERE user_id = :u"
                ),
                {"u": user_id},
            )
        yield BASELINE[10:]

    assert (await client.put(PHOTO, headers=headers, content=body())).status_code == 401
    assert not await _rows(admin_engine, "SELECT 1 FROM user_photos WHERE user_id = :u", user_id)


async def test_session_revoked_during_a_profile_change_keeps_the_new_name(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    """#393: sesi lama tidak menimpa nama pemilik yang sedang mengambil alih akunnya."""
    headers, user_id, _ = await _login(app, client, admin_engine, world.tenant_id)
    async with admin_engine.begin() as conn:  # pengambilalihan: akun dikunci, sesi dimatikan
        await conn.execute(
            text("UPDATE users SET full_name = 'Pemilik' WHERE id = :u"), {"u": user_id}
        )
        late = asyncio.create_task(client.patch(ME, headers=headers, json={"full_name": "Lama"}))
        for _ in range(100):  # tunggu sampai permintaannya menunggu kunci baris akun
            waiting = await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_locks WHERE NOT granted "
                    "AND transactionid = pg_current_xact_id()::xid"
                )
            )
            if waiting:
                break
            await asyncio.sleep(0.02)
        assert waiting
        await conn.execute(
            text(
                "UPDATE auth_sessions SET revoked_at = now(), revoked_reason = 'revoked' "
                "WHERE user_id = :u"
            ),
            {"u": user_id},
        )
    assert (await late).status_code == 401
    names = await _rows(admin_engine, "SELECT full_name FROM users WHERE id = :u", user_id)
    assert [n for (n,) in names] == ["Pemilik"]


async def test_uploads_are_rate_limited_per_user_even_when_invalid(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    headers, *_ = await _login(app, client, admin_engine, world.tenant_id)
    other, *_ = await _login(app, client, admin_engine, world.tenant_id)
    codes = [
        (await client.put(PHOTO, headers=headers, content=b"x")).status_code
        for _ in range(PHOTO_PER_USER[0] + 1)
    ]
    # Jendela tetap bisa berganti tepat di tengah test; selain itu hanya yang terakhir ditolak.
    assert codes[:-1] == [422] * PHOTO_PER_USER[0] and codes[-1] in (429, 422)
    if codes[-1] == 429:
        assert (await client.put(PHOTO, headers=headers, content=BASELINE)).status_code == 429
    assert (await client.put(PHOTO, headers=other, content=BASELINE)).status_code == 200


async def test_member_photo_follows_member_visibility(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    x, y = [ScopeSpec(world.company_x)], [ScopeSpec(world.company_y)]
    view = ["iam.member.view"]
    tenant = world.tenant_id
    admin_x, *_ = await _login(app, client, admin_engine, tenant, permissions=view, scopes=x)
    plain, *_ = await _login(app, client, admin_engine, tenant, permissions=[], scopes=x)
    user_x, _, member_x, _ = await add_member(admin_engine, tenant, scopes=x)
    user_y, _, member_y, _ = await add_member(admin_engine, tenant, scopes=y)

    async def code(headers: Headers, member: Any) -> int:
        return (await client.get(f"{MEMBERS}/{member}/photo", headers=headers)).status_code

    detail = (await client.get(f"{MEMBERS}/{member_x}", headers=admin_x)).json()
    assert detail["photo_updated_at"] is None and await code(admin_x, member_x) == 404
    await add_photo(admin_engine, user_x, clean_photo(BASELINE))
    await add_photo(admin_engine, user_y, clean_photo(BASELINE))
    detail = (await client.get(f"{MEMBERS}/{member_x}", headers=admin_x)).json()
    assert detail["photo_updated_at"]
    photo = await client.get(f"{MEMBERS}/{member_x}/photo", headers=admin_x)
    assert photo.content == clean_photo(BASELINE)
    assert photo.headers["content-type"] == "image/jpeg"
    assert await code(admin_x, member_y) == 404  # member di luar cakupan
    assert await code(admin_x, uuid4()) == 404
    assert await code(plain, member_x) == 403  # tanpa izin melihat member
    # Member yang dinonaktifkan tidak lagi memperlihatkan foto akunnya.
    async with admin_engine.begin() as conn:
        sql = "UPDATE iam_memberships SET status = 'inactive' WHERE id = :m"
        await conn.execute(text(sql), {"m": member_x})
    detail = (await client.get(f"{MEMBERS}/{member_x}", headers=admin_x)).json()
    assert detail["status"] == "inactive" and detail["photo_updated_at"] is None
    assert await code(admin_x, member_x) == 404
