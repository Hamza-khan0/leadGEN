from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from .contracts import DeliveryFilter, PackageJob, PackagePage, PackageRequest, PackageSubmission
from .store import PackagingStore


def create_packaging_router(store: PackagingStore, authorize: Callable[..., None]) -> APIRouter:
    router = APIRouter(prefix="/api/packaging", tags=["Packaging"], dependencies=[Depends(authorize)])

    @router.post("/jobs", status_code=202, responses={200: {"model": PackageSubmission}})
    def submit(request: PackageRequest, response: Response) -> PackageSubmission:
        submission = store.submit(request)
        if submission.disposition == "duplicate":
            response.status_code = 200
        return submission

    @router.get("/jobs")
    def list_jobs(
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        chat_id: str | None = None,
        delivery: DeliveryFilter | None = None,
    ) -> PackagePage:
        return store.list_jobs(after, limit, chat_id, delivery=delivery)

    @router.get("/jobs/{job_id}")
    def get_job(job_id: str) -> PackageJob:
        return store.get(job_id)

    return router
