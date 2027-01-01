"""Batas laju tulis `/iam/*` per pengguna (#260, ADR 0008).

Penulis IAM mengantre pada kunci tenant sambil memegang satu koneksi database, jadi satu pengguna
tidak boleh menumpuk permintaan tanpa batas. Pasang di `dependencies=` rute: dijalankan sebelum
dependency izin, dan hit di-commit sehingga permintaan yang ditolak pun dihitung. Jatahnya per
pengguna lintas tenant. Pencabutan akses (suspend member, cabut undangan) sengaja tidak dibatasi."""

from typing import Annotated

from fastapi import Depends

from app.modules.auth.controllers import CurrentPrincipal, get_auth_service
from app.modules.auth.services import AuthService

IAM_WRITES_PER_USER = (60, 60)  # (permintaan, detik)


async def limit_iam_writes(
    principal: CurrentPrincipal, auth: Annotated[AuthService, Depends(get_auth_service)]
) -> None:
    await auth.enforce_rate("iam-write", str(principal.user_id), IAM_WRITES_PER_USER)


LIMIT_IAM_WRITES = [Depends(limit_iam_writes)]
