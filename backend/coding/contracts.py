from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

Engine = Literal["playwright", "selenium"]
ObservationField = Literal[
    "name", "source_record_id", "location", "website", "business_email", "business_phone", "evidence",
]
JobStatus = Literal["preparing", "waiting_for_templates", "retry", "failed", "ready"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TemplateManifest(StrictModel):
    profiles: list[Text] = ["default"]
    allowed_hosts: list[Text] = []
    source_aliases: dict[Text, Text] = {}

    @field_validator("profiles")
    @classmethod
    def check_profiles(cls, value: list[str]) -> list[str]:
        if not value or len(value) > 20 or len(set(value)) != len(value):
            raise ValueError("Templates require one to twenty unique profiles")
        return value


class TemplateStatus(BaseModel):
    engine: Engine
    status: Literal["available", "missing", "invalid"]
    revision: str | None = None
    profiles: list[str] = []
    error_code: str | None = None


class Adaptation(StrictModel):
    engine: Engine
    profile: str
    search_terms: list[str]
    extraction_fields: list[ObservationField]

    @field_validator("search_terms")
    @classmethod
    def check_terms(cls, values: list[str]) -> list[str]:
        terms = list(dict.fromkeys(term.strip() for term in values if term.strip()))
        if len(terms) > 12 or any(len(term) > 160 for term in terms):
            raise ValueError("Use up to twelve short search terms")
        return terms


class ScraperSource(StrictModel):
    reference: Text
    url: Text


class ScraperConfig(StrictModel):
    schema_version: Literal[1] = 1
    campaign_id: str
    plan_version: int
    engine: Engine
    profile: str
    sources: list[ScraperSource]
    allowed_hosts: list[str]
    business_type: str
    locations: list[str]
    lead_criteria: list[str]
    additional_requirements: list[str]
    max_leads_per_run: int
    search_terms: list[str]
    extraction_fields: list[ObservationField]


class LeadObservation(StrictModel):
    source_url: Text
    observed_at: datetime
    name: Text
    source_record_id: Text | None = None
    location: Text | None = None
    website: Text | None = None
    business_email: Text | None = None
    business_phone: Text | None = None
    evidence: list[Text] = []

    @field_validator("observed_at")
    @classmethod
    def check_time(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("Observation time must include its time zone")
        return value


class CodingJob(BaseModel):
    campaign_id: str
    plan_version: int
    status: JobStatus
    attempts: int
    error_code: str | None
    updated_at: datetime
    artifact_reference: str | None


class ScraperArtifact(BaseModel):
    reference: str
    campaign_id: str
    plan_version: int
    engine: Engine
    template_revision: str
    script_sha256: str
    config: ScraperConfig
    script: str
    smoke_observation_count: int
    created_at: datetime
