from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from ..lead_agents.contracts import ToggleUpdate
from .contracts import DraftingJob, DraftingPage, DraftingRequest, DraftingSetting, DraftingSubmission
from .store import DraftingStore


def create_drafting_router(store: DraftingStore, authorize: Callable[..., None]) -> APIRouter:
    router = APIRouter(prefix="/api/drafting", tags=["Drafting"], dependencies=[Depends(authorize)])

    @router.post("/jobs", status_code=202, responses={200: {"model": DraftingSubmission}})
    def submit(request: DraftingRequest, response: Response) -> DraftingSubmission:
        result = store.submit(request)
        if result.disposition == "duplicate":
            response.status_code = 200
        return result

    @router.get("/jobs/{job_id}")
    def get_job(job_id: str) -> DraftingJob:
        return store.get(job_id)

    @router.get("/results")
    def results(
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        chat_id: str | None = None,
    ) -> DraftingPage:
        return store.results(after, limit, chat_id)

    @router.get("/settings/{chat_id}")
    def get_setting(chat_id: str) -> DraftingSetting:
        return store.get_setting(chat_id)

    @router.patch("/settings/{chat_id}")
    def set_setting(chat_id: str, request: ToggleUpdate) -> DraftingSetting:
        return store.set_setting(chat_id, request.enabled)

    return router
