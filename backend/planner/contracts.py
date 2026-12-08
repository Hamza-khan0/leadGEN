from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, computed_field, field_validator, model_validator

Consumer = Literal["scheduler", "coding"]
JobStatus = Literal["planning", "retry", "needs_clarification", "planned", "failed"]
HandoffStatus = Literal["pending", "ready", "failed"]
ErrorCode = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class ProposalSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference: str
    reason: str


class PlanProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str | None
    business_type: str | None
    locations: list[str]
    sources: list[ProposalSource]
    start_date_local: date | None
    end_date_local: date | None
    runs_per_day: int | None
    run_times_local: list[str]
    weekdays: list[int]
    window_start_local: str | None
    window_end_local: str | None

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if len(value) > 500:
            raise ValueError("A clarification question must fit within 500 characters")
        return value or None


class PlannedSource(BaseModel):
    reference: str
    kind: Literal["url", "name"]
    origin: Literal["user", "planner"]
    reason: str


class CampaignSchedule(BaseModel):
    timezone: str
    start_date_local: date
    end_date_local: date
    weekdays: list[int]
    runs_per_day: int
    run_times_local: list[str]
    first_run_at_utc: datetime
    end_at_utc: datetime
    max_parallel_runs: Literal[1] = 1
    misfire_policy: Literal["coalesce_one_within_window"] = "coalesce_one_within_window"


class CampaignPlan(BaseModel):
    plan_version: Literal[1] = 1
    business_type: str
    locations: list[str]
    sources: list[PlannedSource]
    lead_criteria: list[str]
    additional_requirements: list[str]
    max_leads_per_run: int
    schedule: CampaignSchedule
    assumptions: list[str]


class HandoffReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_version: Literal[1]
    status: Literal["ready", "failed"]
    reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)] | None = None
    error_code: ErrorCode | None = None

    @model_validator(mode="after")
    def validate_result(self):
        if self.status == "ready" and (self.reference is None or self.error_code is not None):
            raise ValueError("A ready handoff requires a reference and has no error code")
        if self.status == "failed" and (self.error_code is None or self.reference is not None):
            raise ValueError("A failed handoff requires an error code and has no reference")
        return self


class HandoffState(BaseModel):
    consumer: Consumer
    status: HandoffStatus
    reference: str | None
    error_code: str | None
    updated_at: datetime


class CampaignView(BaseModel):
    sequence: int
    campaign_id: str
    inbound_id: str
    root_inbound_id: str
    chat_id: str
    created_at: datetime
    plan: CampaignPlan
    handoffs: list[HandoffState]

    @computed_field
    @property
    def activation_ready(self) -> bool:
        return len(self.handoffs) == 2 and all(handoff.status == "ready" for handoff in self.handoffs)

    @model_validator(mode="after")
    def validate_handoffs(self):
        if {handoff.consumer for handoff in self.handoffs} != {"scheduler", "coding"} or len(self.handoffs) != 2:
            raise ValueError("A campaign requires one scheduler and one coding handoff")
        return self


class HandoffBatch(BaseModel):
    campaigns: list[CampaignView]
    next_cursor: int


class PlannerJob(BaseModel):
    inbound_id: str
    root_inbound_id: str
    reply_inbound_id: str | None
    chat_id: str
    status: JobStatus
    attempts: int
    updated_at: datetime
    error_code: str | None
    campaign_id: str | None
    question: str | None


def schedule_reference(campaign_id: str, plan_version: int) -> str:
    return f"schedule:{campaign_id}:{plan_version}"
