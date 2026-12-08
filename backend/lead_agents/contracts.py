import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..coding.contracts import Text
from ..whatsapp.contracts import Identifier

AgentStatus = Literal["queued", "processing", "ready", "skipped", "failed"]
ObservationSequence = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
LINK = re.compile(r"https?://|www\.", re.IGNORECASE)


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LeadSnapshot(InputModel):
    name: Text
    location: Text | None = None
    website: Text | None = None
    business_email: Text | None = None
    business_phone: Text | None = None


class LeadRequest(InputModel):
    campaign_id: Identifier
    lead_id: Identifier
    lead: LeadSnapshot
    observation_sequences: list[ObservationSequence] = Field(min_length=1, max_length=12)

    @field_validator("observation_sequences")
    @classmethod
    def unique_sequences(cls, values: list[int]) -> list[int]:
        return sorted(set(values))


class ToggleUpdate(InputModel):
    enabled: Annotated[bool, Field(strict=True)]


class AgentSetting(BaseModel):
    chat_id: str
    enabled: bool
    updated_at: datetime | None


class EvidenceReference(BaseModel):
    observation_sequence: int
    source_url: str


def plain_text(value: str, limit: int) -> str:
    value = " ".join(value.split())
    if not value or len(value) > limit or LINK.search(value):
        raise ValueError("Use short plain text with source links kept separate")
    return value


class CitedOutput(InputModel):
    evidence_sequences: list[int]

    @field_validator("evidence_sequences")
    @classmethod
    def check_citations(cls, values: list[int]) -> list[int]:
        if not 1 <= len(values) <= 12 or any(value < 1 for value in values):
            raise ValueError("Use one to twelve evidence references")
        return list(dict.fromkeys(values))


class LeadAgentJob(BaseModel):
    id: str
    chat_id: str
    campaign_id: str
    inbound_id: str
    lead_id: str
    lead: LeadSnapshot
    evidence: list[EvidenceReference]
    enabled: bool
    status: AgentStatus
    attempts: int
    error_code: str | None
    completion_sequence: int | None
    created_at: datetime
    updated_at: datetime
