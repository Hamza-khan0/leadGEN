from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ..planner.contracts import CampaignPlan
from ..whatsapp.contracts import ErrorCode

ScheduleStatus = Literal["staged", "blocked", "active", "completed"]
RunStatus = Literal["queued", "running", "succeeded", "partially_succeeded", "failed", "skipped"]
ClaimToken = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class ScheduleView(BaseModel):
    campaign_id: str
    plan_version: int
    status: ScheduleStatus
    end_at: datetime
    activated_at: datetime | None
    next_run_at: datetime | None
    created_at: datetime
    updated_at: datetime


class RunCounts(BaseModel):
    discovered: int = Field(ge=0)
    added: int = Field(ge=0)
    matched: int = Field(ge=0)

    @model_validator(mode="after")
    def check_totals(self):
        if self.added + self.matched > self.discovered:
            raise ValueError("Added and matched counts cannot exceed discovered leads")
        return self


class Heartbeat(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_token: ClaimToken


class RunResult(Heartbeat):
    outcome: Literal["succeeded", "partially_succeeded", "failed", "skipped", "retry"]
    counts: RunCounts | None = None
    error_code: ErrorCode | None = None

    @model_validator(mode="after")
    def check_error(self):
        if self.outcome in {"succeeded", "partially_succeeded"} and self.counts is None:
            raise ValueError("Successful runs require counts, including zero-result runs")
        if self.outcome == "succeeded" and self.error_code is not None:
            raise ValueError("A successful run cannot have an error code")
        if self.outcome in {"failed", "skipped", "retry"} and self.error_code is None:
            raise ValueError("An error code is required for failed, skipped, or retry outcomes")
        return self


class RunView(BaseModel):
    sequence: int
    id: str
    campaign_id: str
    plan_version: int
    status: RunStatus
    scheduled_at: datetime
    scraper_reference: str
    attempts: int
    coalesced_slots: int
    error_code: str | None
    counts: RunCounts | None
    created_at: datetime
    updated_at: datetime


class RunClaim(BaseModel):
    run: RunView
    plan: CampaignPlan
    claim_token: str
    lease_expires_at: datetime


class RunBatch(BaseModel):
    runs: list[RunView]
    next_cursor: int
