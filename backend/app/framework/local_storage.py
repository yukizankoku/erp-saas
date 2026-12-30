"""Rute dev untuk URL bertanda tangan adapter storage `local`/`memory` (#161, ADR 0009).

Publik tanpa autentikasi: otorisasi HANYA lewat tanda tangan HMAC. Hanya dipasang di
environment local/test dan hanya untuk backend storage local/memory.
"""

import json
from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from app.core.adapters.storage import (
    LocalFileStorage,
    MemoryStorage,
    _normalize_response_headers,
)
from app.core.config import Settings
from app.core.iam.markers import public_endpoint
from app.core.ports.providers import get_storage_provider
from app.core.ports.storage import ObjectStorage
from app.core.tenancy.context import tenant_context
from app.framework.body_limit import SELF_LIMITED
from app.framework.errors import RecordNotFound, StorageBodyTooLarge, StorageUrlInvalid

router = APIRouter(dependencies=[Depends(public_endpoint)], include_in_schema=False)
_PATH = "/_local-storage/{key:path}"
StorageProvider = Annotated[Callable[[], ObjectStorage], Depends(get_storage_provider)]


def local_storage_routes_enabled(settings: Settings) -> bool:
    # Hanya local/test: preview juga dideploy dan STORAGE_BACKEND default "local".
    return settings.storage_backend in ("local", "memory") and settings.environment in (
        "local",
        "test",
    )


def _authorize(
    request: Request, storage: ObjectStorage, key: str, content_type: str
) -> tuple[UUID, int, dict[str, str]]:
    """(tenant, max_bytes, header respons) bila tanda tangan sah; selain itu 403 seragam."""
    invalid = StorageUrlInvalid(StorageUrlInvalid.code)
    if not isinstance(storage, LocalFileStorage | MemoryStorage):
        raise invalid
    query = request.query_params
    try:
        prefix, tenant, *_ = key.split("/")
        tenant_id = UUID(tenant)
        exp = int(query["exp"])
        max_bytes = int(query.get("max_bytes", "0"))
        raw = json.loads(query["rh"]) if "rh" in query else {}
        if prefix != "t" or not isinstance(raw, dict):
            raise invalid
        if not all(isinstance(value, str) for value in raw.values()):
            raise invalid
        # Normalisasi sekali: dict yang diverifikasi = dict yang dikirim di respons.
        headers = _normalize_response_headers(raw)
        with tenant_context(tenant_id):
            # `compare_digest` menolak str non-ASCII dengan TypeError → ikut 403.
            valid = storage.signer.verify_signed(
                request.method, key, exp, query["sig"], content_type, max_bytes, headers
            )
    except (KeyError, ValueError, TypeError, RecursionError):
        raise invalid from None
    if not valid:
        raise invalid
    return tenant_id, max_bytes, dict(headers)


async def _read_limited(request: Request, max_bytes: int) -> bytes:
    too_large = StorageBodyTooLarge(StorageBodyTooLarge.code)
    declared = request.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > max_bytes:
        raise too_large
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max_bytes:
            raise too_large
    return bytes(body)


@router.put(_PATH, status_code=204, max_body_size=SELF_LIMITED)
async def upload_object(key: str, request: Request, provider: StorageProvider) -> Response:
    storage = provider()
    content_type = request.headers.get("content-type", "")
    tenant_id, max_bytes, _ = _authorize(request, storage, key, content_type)
    data = await _read_limited(request, max_bytes)
    with tenant_context(tenant_id):
        await storage.put(key, data, content_type)
    return Response(status_code=204)


@router.get(_PATH)
async def download_object(key: str, request: Request, provider: StorageProvider) -> Response:
    storage = provider()
    tenant_id, _, headers = _authorize(request, storage, key, "")
    try:
        with tenant_context(tenant_id):
            data = await storage.get(key)
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        raise RecordNotFound(RecordNotFound.code) from None
    headers.setdefault("content-type", "application/octet-stream")
    headers["x-content-type-options"] = "nosniff"
    headers["cache-control"] = "private, no-store"
    headers["content-security-policy"] = "sandbox"  # proxy dev menyajikan di origin SPA
    return Response(data, headers=headers)
