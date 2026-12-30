"""Saved view pribadi (CORE-UX-01, ADR 0019 §3).

Setiap operasi mensyaratkan izin `view` model-nya dan modul aktif (aturan yang sama dengan
metadata model: kegagalan = 404 identik). Service tidak commit.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app.core.modules.registry import ModuleRegistry
from app.framework.errors import RecordNotFound, VersionConflict
from app.modules.iam.access import AccessContext
from app.modules.meta.service import authorize_model
from app.modules.views.errors import ViewLimitReached, ViewNameConflict
from app.modules.views.models import SavedView
from app.modules.views.repositories import SavedViewRepository, ViewRows
from app.modules.views.schemas import ViewCreate, ViewUpdate

MAX_VIEWS_PER_MODEL = 50


class SavedViewService:
    def __init__(self, session: AsyncSession, registry: ModuleRegistry) -> None:
        self.session = session
        self.registry = registry
        self.repo = SavedViewRepository(session)

    async def _authorize(self, access: AccessContext, model_key: str) -> None:
        await authorize_model(self.session, self.registry, access, model_key)

    async def list(self, access: AccessContext, model_key: str) -> ViewRows:
        await self._authorize(access, model_key)
        return await self.repo.list_owned(access.user_id, model_key)

    async def create(self, access: AccessContext, data: ViewCreate) -> SavedView:
        await self._authorize(access, data.model)
        await self.repo.lock(access.user_id, data.model)
        if await self.repo.name_taken(access.user_id, data.model, data.name):
            raise ViewNameConflict()
        if await self.repo.count_owned(access.user_id, data.model) >= MAX_VIEWS_PER_MODEL:
            raise ViewLimitReached()
        if data.is_default:
            await self.repo.clear_default(access.user_id, data.model)
        view = SavedView(
            user_id=access.user_id,
            model_key=data.model,
            name=data.name,
            definition=data.definition.model_dump(),
            is_default=data.is_default,
        )
        self.session.add(view)
        await self.session.flush()
        return view

    async def _locked(self, access: AccessContext, view_id: UUID) -> SavedView:
        """View milik pemanggil, dibaca ulang setelah kunci tulisnya dipegang."""
        view = await self.repo.get_owned(access.user_id, view_id)
        if view is None:
            raise RecordNotFound()
        await self._authorize(access, view.model_key)
        await self.repo.lock(access.user_id, view.model_key)
        view = await self.repo.get_owned(access.user_id, view_id)
        if view is None:
            raise RecordNotFound()
        return view

    async def update(
        self, access: AccessContext, view_id: UUID, data: ViewUpdate, *, expected_version: int
    ) -> SavedView:
        view = await self._locked(access, view_id)
        if view.version != expected_version:
            raise VersionConflict()
        if data.name is not None:
            if await self.repo.name_taken(
                access.user_id, view.model_key, data.name, exclude=view.id
            ):
                raise ViewNameConflict()
            view.name = data.name
        if data.definition is not None:
            view.definition = data.definition.model_dump()
        await self._flush()
        return view

    async def delete(self, access: AccessContext, view_id: UUID) -> None:
        view = await self._locked(access, view_id)
        await self.session.delete(view)
        await self._flush()

    async def set_default(
        self, access: AccessContext, view_id: UUID, *, is_default: bool
    ) -> SavedView:
        view = await self._locked(access, view_id)
        if view.is_default != is_default:
            if is_default:
                await self.repo.clear_default(access.user_id, view.model_key)
            view.is_default = is_default
            await self._flush()
        return view

    async def _flush(self) -> None:
        try:
            await self.session.flush()
        except StaleDataError as exc:
            raise VersionConflict() from exc
