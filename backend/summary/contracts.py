from typing import Literal

from pydantic import BaseModel, field_validator

from ..lead_agents.contracts import (
    AgentSetting, CitedOutput, EvidenceReference, LeadAgentJob, LeadRequest, ToggleUpdate, plain_text,
)

MatchStatus = Literal["supported", "partial", "unclear"]


class SummaryRequest(LeadRequest):
    pass


class SummarySetting(AgentSetting):
    pass


class SummaryDraft(CitedOutput):
    summary: str
    match_status: MatchStatus
    match_reason: str

    @field_validator("summary", "match_reason")
    @classmethod
    def clean_text(cls, value: str, info) -> str:
        return plain_text(value, 420 if info.field_name == "summary" else 300)


class GroundedSummary(BaseModel):
    summary: str
    match_status: MatchStatus
    match_reason: str
    citations: list[EvidenceReference]


class SummaryJob(LeadAgentJob):
    summary: GroundedSummary | None


class SummarySubmission(BaseModel):
    disposition: Literal["accepted", "duplicate"]
    job: SummaryJob


class SummaryPage(BaseModel):
    jobs: list[SummaryJob]
    next_cursor: int
