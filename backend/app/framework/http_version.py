"""`If-Match`/`ETag` untuk optimistic locking di endpoint (ADR 0004)."""

import re
from typing import Annotated

from fastapi import Depends, Header, Response

from app.framework.errors import PreconditionRequired

_IF_MATCH = re.compile(r'(?:W/)?"?(\d{1,9})"?')


def _expected_version(if_match: Annotated[str | None, Header(alias="If-Match")] = None) -> int:
    match = _IF_MATCH.fullmatch((if_match or "").strip())
    if match is None:
        raise PreconditionRequired()
    return int(match.group(1))


IfMatch = Annotated[int, Depends(_expected_version)]


def set_etag(response: Response, version: int) -> None:
    response.headers["ETag"] = f'"{version}"'
