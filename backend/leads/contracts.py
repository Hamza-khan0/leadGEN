from datetime import datetime

from pydantic import BaseModel

from ..lead_agents.contracts import LeadSnapshot
from ..packaging.contracts import PackageJob, PackageStatus
from ..whatsapp.contracts import Status


class LeadView(BaseModel):
    sequence: int
    id: str
    chat_id: str
    lead: LeadSnapshot
    first_seen: datetime
    last_seen: datetime
    package_id: str | None
    package_status: PackageStatus | None = None
    outbound_status: Status | None = None
    error_code: str | None


class LeadPage(BaseModel):
    leads: list[LeadView]
    next_cursor: int


class LeadEvidence(BaseModel):
    sequence: int
    campaign_id: str
    source_url: str
    observed_at: datetime


class LeadDetail(LeadView):
    requested_id: str
    package: PackageJob | None
    observations: list[LeadEvidence]
    next_observation_cursor: int
