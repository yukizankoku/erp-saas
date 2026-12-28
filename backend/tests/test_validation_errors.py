"""Respons 422 berukuran terbatas (#257): jumlah entri `errors` dibatasi untuk semua endpoint."""

from typing import Any

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

from app.framework.errors import (
    MAX_LOC_CHARS,
    MAX_VALIDATION_ERRORS,
    register_record_error_handlers,
)


class _Body(BaseModel):
    codes: list[int]
    name: str
    qty: int


class _Strict(_Body, extra="forbid"):
    pass


async def _errors(body: dict[str, Any], model: type[_Body] = _Body) -> list[dict[str, Any]]:
    app = FastAPI()
    register_record_error_handlers(app)

    @app.post("/x")
    async def x(body: model) -> None: ...  # type: ignore[valid-type]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/x", json=body)
    assert (response.status_code, response.json()["code"]) == (422, "request.invalid")
    return list(response.json()["errors"])


async def test_long_list_is_capped_and_other_fields_stay_visible() -> None:
    errors = await _errors({"codes": ["x"] * 2000, "qty": "y"})
    assert len(errors) == MAX_VALIDATION_ERRORS
    locs = [e["loc"] for e in errors]
    # Field setelah daftar panjang tetap ada; urutan asli dipertahankan.
    assert locs[-2:] == [["body", "name"], ["body", "qty"]]
    assert locs[:3] == [["body", "codes", "0"], ["body", "codes", "1"], ["body", "codes", "2"]]


async def test_many_unknown_fields_are_capped_too() -> None:
    errors = await _errors({f"f{i}": i for i in range(500)}, _Strict)
    assert len(errors) == MAX_VALIDATION_ERRORS


async def test_long_unknown_field_name_is_not_echoed_in_full() -> None:
    errors = await _errors({"codes": [], "name": "a", "qty": 1, "x" * 10_000: 1}, _Strict)
    assert [e["loc"] for e in errors] == [["body", "x" * MAX_LOC_CHARS]]


async def test_short_lists_are_unchanged() -> None:
    errors = await _errors({"codes": ["x"] * 3})
    assert [e["loc"] for e in errors] == [
        ["body", "codes", "0"],
        ["body", "codes", "1"],
        ["body", "codes", "2"],
        ["body", "name"],
        ["body", "qty"],
    ]
