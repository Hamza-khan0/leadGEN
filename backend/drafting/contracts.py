from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

from ..lead_agents.contracts import (
    AgentSetting, CitedOutput, EvidenceReference, InputModel, LeadAgentJob, LeadRequest, plain_text,
)

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Purpose = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class DraftingContext(InputModel):
    sender_name: ShortText | None = None
    sender_business: ShortText | None = None
    purpose: Purpose | None = None
    language: ShortText | None = None
    tone: Literal["professional", "friendly", "concise"] = "professional"


class DraftingRequest(LeadRequest):
    context: DraftingContext = Field(default_factory=DraftingContext)


class DraftingSetting(AgentSetting):
    pass


class DraftProposal(CitedOutput):
    message: str

    @field_validator("message")
    @classmethod
    def clean_message(cls, value: str) -> str:
        return plain_text(value, 480)


class GroundedDraft(BaseModel):
    message: str
    citations: list[EvidenceReference]
    requires_review: Literal[True] = True


class DraftingJob(LeadAgentJob):
    context: DraftingContext
    draft: GroundedDraft | None


class DraftingSubmission(BaseModel):
    disposition: Literal["accepted", "duplicate"]
    job: DraftingJob


class DraftingPage(BaseModel):
    jobs: list[DraftingJob]
    next_cursor: int
