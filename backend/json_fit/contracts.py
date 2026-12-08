import re
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

ParseStatus = Literal["ready", "needs_clarification", "ignored", "invalid_reference"]
RUN_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")


class ExtractedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    business_type: str | None
    locations: list[str]
    requested_sources: list[str]
    lead_criteria: list[str]
    runs_per_day: int | None
    run_times_local: list[str]
    timezone: str | None
    start_date_local: date | None
    end_date_local: date | None
    max_leads_per_run: int | None
    schedule_notes: list[str]
    additional_requirements: list[str]

    @field_validator("business_type", "timezone")
    @classmethod
    def clean_scalar(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator(
        "locations", "requested_sources", "lead_criteria", "run_times_local",
        "schedule_notes", "additional_requirements",
    )
    @classmethod
    def clean_items(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in values if item.strip()))

    @field_validator("run_times_local")
    @classmethod
    def validate_times(cls, values: list[str]) -> list[str]:
        if any(RUN_TIME.fullmatch(value) is None for value in values):
            raise ValueError("Explicit run times must use 24-hour HH:MM format")
        return values

    def consistency_question(self) -> str | None:
        if self.runs_per_day is not None and self.runs_per_day < 1:
            return "How many times per day should the campaign run?"
        if self.max_leads_per_run is not None and self.max_leads_per_run < 1:
            return "What positive number should I use as the maximum leads per run?"
        if self.runs_per_day is not None and self.run_times_local:
            if len(self.run_times_local) != self.runs_per_day:
                return "Should I use the number of runs per day or the specific times you listed?"
        if self.start_date_local and self.end_date_local and self.start_date_local > self.end_date_local:
            return "What start and end dates should I use? The start date comes after the end date."
        return None


class LeadRequest(ExtractedRequest):
    schema_version: Literal[1] = 1

    @model_validator(mode="after")
    def require_consistency(self):
        question = self.consistency_question()
        if question:
            raise ValueError(question)
        return self


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disposition: Literal["request", "clarify", "ignore"]
    request: ExtractedRequest | None
    question: str | None

    @model_validator(mode="after")
    def check_disposition(self):
        if self.disposition == "request":
            valid = self.request is not None and self.question is None
        elif self.disposition == "clarify":
            valid = self.request is None and self.question is not None and 0 < len(self.question.strip()) <= 500
        else:
            valid = self.request is None and self.question is None
        if not valid:
            raise ValueError("Extraction fields must match its disposition")
        return self


class ParseDecision(BaseModel):
    status: ParseStatus
    request: LeadRequest | None = None
    user_message: str | None = None


class ParseResult(ParseDecision):
    sequence: int
    inbound_id: str
    parent_inbound_id: str | None
    root_inbound_id: str
    chat_id: str
    received_at: datetime


class PlannerBatch(BaseModel):
    requests: list[ParseResult]
    next_cursor: int
