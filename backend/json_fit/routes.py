from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from .contracts import ParseResult, PlannerBatch
from .store import JsonFitStore


def create_json_fit_router(store: JsonFitStore, authorize: Callable[..., None]) -> APIRouter:
    router = APIRouter(
        prefix="/api/json-fit", tags=["JSON FIT"], dependencies=[Depends(authorize)]
    )

    @router.get("/requests")
    def get_ready_requests(
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ) -> PlannerBatch:
        return store.ready_batch(after, limit)

    @router.get("/requests/{inbound_id}")
    def get_request(inbound_id: str) -> ParseResult:
        result = store.get(inbound_id)
        if result is None:
            raise HTTPException(status_code=404, detail="No parse result for that inbound message")
        return result

    return router
