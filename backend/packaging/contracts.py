from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from ..drafting.contracts import DraftingContext
from ..lead_agents.contracts import AgentStatus, LeadRequest, LeadSnapshot
from ..whatsapp.contracts import Status

PackageStatus = Literal["waiting", "packaged", "blocked"]
DeliveryFilter = Literal["pending", "delivered", "attention"]


class PackageRequest(LeadRequest):
    drafting_context: DraftingContext | None = None


class PackageJob(BaseModel):
    sequence: int
    id: str
    chat_id: str
    campaign_id: str
    inbound_id: str
    lead_id: str
    lead: LeadSnapshot
    summary_job_id: str
    summary_status: AgentStatus
    summary_enabled: bool
    drafting_job_id: str
    drafting_status: AgentStatus
    drafting_enabled: bool
    status: PackageStatus
    payload: str | None
    outbound_message_id: str | None
    outbound_status: Status | None
    outbound_error_code: str | None
    provider_message_id: str | None
    error_code: str | None
    created_at: datetime
    updated_at: datetime


class PackageSubmission(BaseModel):
    disposition: Literal["accepted", "duplicate"]
    job: PackageJob


class PackagePage(BaseModel):
    jobs: list[PackageJob]
    next_cursor: int
