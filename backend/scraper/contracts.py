from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..coding.contracts import LeadObservation
from ..whatsapp.contracts import ErrorCode

SourceStatus = Literal["ok", "partial", "failed", "skipped"]


class SourceResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_index: int = Field(ge=0)
    status: SourceStatus
    pages: int = Field(ge=0, le=10)
    error_code: ErrorCode | None = None
    retryable: bool = False

    @model_validator(mode="after")
    def validate_error(self):
        if (self.status == "ok") != (self.error_code is None):
            raise ValueError("Only successful sources omit the error code")
        return self


class RawSourceResult(SourceResult):
    observations: list[Any]


class BrowserOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[RawSourceResult]


class SourceView(SourceResult):
    run_id: str
    seed_url: str


class ObservationView(BaseModel):
    sequence: int
    run_id: str
    campaign_id: str
    source_index: int
    seed_url: str
    observed_at: datetime
    observation: LeadObservation


class ObservationPage(BaseModel):
    observations: list[ObservationView]
    next_cursor: int


@dataclass
class ValidatedSource:
    result: SourceResult
    seed_url: str
    observations: list[LeadObservation]
    discovered: int
