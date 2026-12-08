from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from .contracts import Heartbeat, RunBatch, RunClaim, RunResult, RunView, ScheduleView
from .store import SchedulerStore

Cursor = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


def create_scheduler_router(store: SchedulerStore, authorize: Callable[..., None]) -> APIRouter:
    router = APIRouter(prefix="/api/scheduler", tags=["Scheduler"], dependencies=[Depends(authorize)])

    @router.get("/campaigns/{campaign_id}")
    def campaign_schedule(campaign_id: str) -> ScheduleView:
        return store.schedule(campaign_id)

    @router.get("/runs")
    def list_runs(after: Cursor = 0, limit: Limit = 25, campaign_id: str | None = None) -> RunBatch:
        return store.list_runs(after, limit, campaign_id)

    @router.get("/runs/{run_id}")
    def get_run(run_id: str) -> RunView:
        return store.run(run_id)

    @router.post("/runs/claim", response_model=RunClaim, responses={204: {"description": "Queue empty"}})
    def claim_run() -> RunClaim | Response:
        return store.claim() or Response(status_code=204)

    @router.post("/runs/{run_id}/heartbeat")
    def heartbeat(run_id: str, payload: Heartbeat) -> dict[str, datetime]:
        return {"lease_expires_at": store.heartbeat(run_id, payload.claim_token)}

    @router.post("/runs/{run_id}/result")
    def report_run(run_id: str, payload: RunResult) -> RunView:
        return store.report(run_id, payload)

    return router
