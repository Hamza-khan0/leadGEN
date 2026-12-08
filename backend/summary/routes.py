from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from .contracts import SummaryJob, SummaryPage, SummaryRequest, SummarySetting, SummarySubmission, ToggleUpdate
from .store import SummaryStore


def create_summary_router(store: SummaryStore, authorize: Callable[..., None]) -> APIRouter:
    router = APIRouter(prefix="/api/summary", tags=["Summary"], dependencies=[Depends(authorize)])

    @router.post("/jobs", status_code=202, responses={200: {"model": SummarySubmission}})
    def submit(request: SummaryRequest, response: Response) -> SummarySubmission:
        result = store.submit(request)
        if result.disposition == "duplicate":
            response.status_code = 200
        return result

    @router.get("/jobs/{job_id}")
    def get_job(job_id: str) -> SummaryJob:
        return store.get(job_id)

    @router.get("/results")
    def results(
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        chat_id: str | None = None,
    ) -> SummaryPage:
        return store.results(after, limit, chat_id)

    @router.get("/settings/{chat_id}")
    def get_setting(chat_id: str) -> SummarySetting:
        return store.get_setting(chat_id)

    @router.patch("/settings/{chat_id}")
    def set_setting(chat_id: str, request: ToggleUpdate) -> SummarySetting:
        return store.set_setting(chat_id, request.enabled)

    return router
