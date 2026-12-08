from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from .contracts import LeadDetail, LeadPage
from .store import LeadStore

Cursor = Annotated[int, Query(ge=0, le=2**63 - 1)]
Limit = Annotated[int, Query(ge=1, le=100)]
TextFilter = Annotated[str | None, Query(min_length=1, max_length=250)]


def create_lead_router(store: LeadStore, authorize: Callable[..., None]) -> APIRouter:
    router = APIRouter(prefix="/api/leads", tags=["Leads"], dependencies=[Depends(authorize)])

    @router.get("")
    def list_leads(
        after: Cursor = 0, limit: Limit = 25, chat_id: TextFilter = None, campaign_id: TextFilter = None,
        search: TextFilter = None, source_url: TextFilter = None, seen_since: datetime | None = None,
    ) -> LeadPage:
        return store.list(
            after, limit, chat_id=chat_id, campaign_id=campaign_id, search=search,
            source_url=source_url, seen_since=seen_since,
        )

    @router.get("/{lead_id}")
    def lead_detail(lead_id: str, after: Cursor = 0, limit: Limit = 25) -> LeadDetail:
        return store.detail(lead_id, after, limit)

    return router
