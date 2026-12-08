from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from .contracts import ObservationPage, SourceView
from .store import ObservationStore

Cursor = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


def create_scraper_router(store: ObservationStore, authorize: Callable[..., None]) -> APIRouter:
    router = APIRouter(prefix="/api/scraper", tags=["Scraper"], dependencies=[Depends(authorize)])

    @router.get("/observations")
    def list_observations(after: Cursor = 0, limit: Limit = 25, run_id: str | None = None) -> ObservationPage:
        return store.observations(after, limit, run_id=run_id)

    @router.get("/runs/{run_id}/sources")
    def list_run_sources(run_id: str) -> list[SourceView]:
        return store.sources(run_id)

    return router
