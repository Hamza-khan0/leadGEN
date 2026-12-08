from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from .contracts import CampaignView, Consumer, HandoffBatch, HandoffReceipt, PlannerJob
from .store import PlannerStore

Cursor = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


def create_planner_router(store: PlannerStore, authorize: Callable[..., None]) -> APIRouter:
    router = APIRouter(prefix="/api/planner", tags=["Planner"], dependencies=[Depends(authorize)])

    @router.get("/requests/{inbound_id}")
    def get_job(inbound_id: str) -> PlannerJob:
        return store.job(inbound_id)

    @router.get("/campaigns")
    def list_campaigns(after: Cursor = 0, limit: Limit = 25) -> HandoffBatch:
        return store.list_campaigns(after, limit)

    @router.get("/campaigns/{campaign_id}")
    def get_campaign(campaign_id: str) -> CampaignView:
        return store.campaign(campaign_id)

    @router.get("/handoffs/{consumer}")
    def list_handoffs(consumer: Consumer, after: Cursor = 0, limit: Limit = 25) -> HandoffBatch:
        return store.list_campaigns(after, limit, consumer)

    @router.put("/handoffs/{consumer}/{campaign_id}")
    def report_handoff(consumer: Consumer, campaign_id: str, receipt: HandoffReceipt) -> CampaignView:
        return store.report(campaign_id, consumer, receipt)

    return router
