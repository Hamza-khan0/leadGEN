from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, StrictBool, model_validator

from .drafting.store import DraftingStore
from .lead_agents.contracts import AgentSetting
from .packaging.store import DELIVERY_WHERE
from .planner.contracts import CampaignView
from .planner.store import PlannerStore
from .scheduler.contracts import RunBatch, ScheduleView
from .scheduler.store import SchedulerStore
from .storage import sqlite_connection
from .summary.store import SummaryStore
from .whatsapp.store import ChatNotAllowed, MessageNotFound

Cursor = Annotated[int, Query(ge=0, le=2**63 - 1)]
Limit = Annotated[int, Query(ge=1, le=100)]
Chat = Annotated[str, Query(min_length=1, max_length=256)]


class CampaignStatus(BaseModel):
    campaign: CampaignView
    schedule: ScheduleView | None


class CampaignPage(BaseModel):
    campaigns: list[CampaignStatus]
    next_cursor: int


class AgentSettings(BaseModel):
    summary: AgentSetting
    drafting: AgentSetting


class DashboardStats(BaseModel):
    leads: int
    active_campaigns: int
    pending: int
    delivered: int


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: StrictBool | None = None
    drafting: StrictBool | None = None

    @model_validator(mode="after")
    def validate_updates(self):
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Supply at least one agent setting as a boolean")
        return self


def create_overview_router(
    planner: PlannerStore, scheduler: SchedulerStore, summary: SummaryStore, drafting: DraftingStore,
    authorize: Callable[..., None],
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["Dashboard data"], dependencies=[Depends(authorize)])

    def campaign_status(campaign: CampaignView) -> CampaignStatus:
        try:
            schedule = scheduler.schedule(campaign.campaign_id)
        except MessageNotFound:
            schedule = None
        return CampaignStatus(campaign=campaign, schedule=schedule)

    @router.get("/campaigns")
    def list_campaigns(after: Cursor = 0, limit: Limit = 25, chat_id: Chat | None = None) -> CampaignPage:
        page = planner.list_campaigns(after, limit, chat_id=chat_id)
        return CampaignPage(campaigns=[campaign_status(row) for row in page.campaigns], next_cursor=page.next_cursor)

    @router.get("/campaigns/{campaign_id}")
    def get_campaign(campaign_id: str) -> CampaignStatus:
        return campaign_status(planner.campaign(campaign_id))

    @router.get("/campaigns/{campaign_id}/runs")
    def campaign_runs(campaign_id: str, after: Cursor = 0, limit: Limit = 25) -> RunBatch:
        try:
            return scheduler.list_runs(after, limit, campaign_id)
        except MessageNotFound:
            planner.campaign(campaign_id)
            return RunBatch(runs=[], next_cursor=after)

    @router.get("/dashboard/stats")
    def stats(chat_id: Chat | None = None) -> DashboardStats:
        if chat_id is not None and chat_id not in summary.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")
        chats = [chat_id] if chat_id is not None else sorted(summary.allowed_chats)
        with sqlite_connection(summary.db_path) as connection:
            row = connection.execute(
                f"""
                WITH scoped(chat_id) AS (VALUES {", ".join("(?)" for _ in chats)})
                SELECT
                    (SELECT count(*) FROM canonical_leads
                     WHERE chat_id IN scoped AND merged_into IS NULL) AS leads,
                    (SELECT count(*) FROM campaign_schedules AS schedule
                     JOIN campaign_plans AS plan ON plan.campaign_id = schedule.campaign_id
                     JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
                     WHERE schedule.status = 'active' AND inbox.chat_id IN scoped) AS active_campaigns,
                    (SELECT count(*) FROM packaging_jobs AS package
                     LEFT JOIN whatsapp_messages AS outbox ON outbox.id = package.outbound_message_id
                     WHERE package.chat_id IN scoped AND {DELIVERY_WHERE["pending"]}) AS pending,
                    (SELECT count(*) FROM packaging_jobs AS package
                     JOIN whatsapp_messages AS outbox ON outbox.id = package.outbound_message_id
                     WHERE package.chat_id IN scoped AND {DELIVERY_WHERE["delivered"]}) AS delivered
                """,
                chats,
            ).fetchone()
        return DashboardStats(**dict(row))

    def settings_for_chat(chat_id: str, patch: SettingsPatch | None = None) -> AgentSettings:
        if chat_id not in summary.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")
        with sqlite_connection(summary.db_path, write=patch is not None) as connection:
            if patch is None:
                connection.execute("BEGIN")
            settings = {}
            for store in (summary, drafting):
                changed = getattr(patch, store.agent, None)
                settings[store.agent] = (
                    store.get_setting(chat_id, connection=connection) if changed is None
                    else store.set_setting(chat_id, changed, connection=connection)
                )
            return AgentSettings(**settings)

    @router.get("/settings")
    def get_settings(chat_id: Chat) -> AgentSettings:
        return settings_for_chat(chat_id)

    @router.patch("/settings")
    def patch_settings(chat_id: Chat, payload: SettingsPatch) -> AgentSettings:
        return settings_for_chat(chat_id, payload)

    return router
