from urllib.parse import urlsplit

from pydantic import ValidationError

from ..coding.contracts import LeadObservation, ScraperConfig
from ..coding.store import CodingStore
from ..scheduler.contracts import RunClaim, RunResult
from ..scheduler.store import SchedulerStore
from ..whatsapp.store import MessageConflict, MessageNotFound
from .contracts import BrowserOutput, SourceResult, ValidatedSource
from .network import SourceError, address
from .runtime import ExecutionError, ScraperRuntime
from .store import ObservationStore

def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").rstrip(".").encode("idna").decode("ascii").casefold()
    except (ValueError, UnicodeError):
        return ""


def validate_output(raw, config: ScraperConfig) -> list[ValidatedSource]:
    if not config.sources:
        raise ExecutionError("scraper_artifact_scope")
    if isinstance(raw, list):
        # Older registered templates return a flat list without individual source outcomes.
        by_host = {}
        groups = [[] for _ in config.sources]
        for index, source in enumerate(config.sources):
            by_host.setdefault(_host(source.url), index)
        for item in raw:
            host = _host(str(item.get("source_url", ""))) if isinstance(item, dict) else ""
            groups[by_host.get(host, 0)].append(item)
        raw = {"sources": [
            {"source_index": index, "status": "ok", "pages": 0, "observations": rows}
            for index, rows in enumerate(groups)
        ]}
    try:
        output = BrowserOutput.model_validate(raw)
    except ValidationError:
        raise ExecutionError("invalid_scraper_output") from None
    if sorted(item.source_index for item in output.sources) != list(range(len(config.sources))):
        raise ExecutionError("invalid_source_results")
    if sum(len(item.observations) for item in output.sources) > config.max_leads_per_run:
        raise ExecutionError("scraper_lead_cap_exceeded")

    validated = []
    for item in sorted(output.sources, key=lambda source: source.source_index):
        seed_url = config.sources[item.source_index].url
        rows = []
        for candidate in item.observations:
            try:
                observation = LeadObservation.model_validate(candidate)
                address(observation.source_url, {_host(seed_url)})
            except (ValidationError, SourceError):
                continue
            rows.append(observation)
        metadata = item.model_dump(exclude={"observations"})
        if len(rows) < len(item.observations):
            metadata.update(status="partial" if rows else "failed", error_code="invalid_observations", retryable=False)
        if item.status in {"failed", "skipped"} and rows:
            raise ExecutionError("invalid_source_results")
        validated.append(ValidatedSource(SourceResult.model_validate(metadata), seed_url, rows, len(item.observations)))
    return validated


class ScraperService:
    def __init__(
        self, scheduler: SchedulerStore, coding: CodingStore, observations: ObservationStore, runtime: ScraperRuntime,
    ) -> None:
        self.scheduler = scheduler
        self.coding = coding
        self.observations = observations
        self.runtime = runtime

    def process_next(self) -> bool:
        claim = self.scheduler.claim()
        if claim is None:
            return False
        try:
            self._process(claim)
        except MessageConflict:
            # A lost lease leaves the run and observation transaction untouched.
            pass
        return True

    def _process(self, claim: RunClaim) -> None:
        run = claim.run
        try:
            artifact = self.coding.artifact(run.scraper_reference)
        except (MessageNotFound, MessageConflict, ValidationError):
            self.scheduler.report(run.id, RunResult(
                claim_token=claim.claim_token, outcome="failed", error_code="invalid_scraper_artifact",
            ))
            return
        try:
            if (artifact.campaign_id, artifact.plan_version, artifact.config.max_leads_per_run) != (
                run.campaign_id, run.plan_version, claim.plan.max_leads_per_run,
            ):
                raise ExecutionError("scraper_artifact_scope")
            if len(artifact.config.sources) != len(claim.plan.sources) or any(
                configured.reference != planned.reference or (planned.kind == "url" and configured.url != planned.reference)
                for configured, planned in zip(artifact.config.sources, claim.plan.sources, strict=True)
            ):
                raise ExecutionError("scraper_artifact_scope")
            if {_host(source.url) for source in artifact.config.sources} != {
                host.encode("idna").decode("ascii").casefold() for host in artifact.config.allowed_hosts
            }:
                raise ExecutionError("scraper_artifact_scope")
            output = self.runtime.execute(artifact, lambda: self.scheduler.heartbeat(run.id, claim.claim_token))
            sources = validate_output(output, artifact.config)
        except ExecutionError as error:
            self.scheduler.report(run.id, RunResult(
                claim_token=claim.claim_token, outcome="retry" if error.retryable else "failed", error_code=error.code,
            ))
            return

        self.observations.finish(self.scheduler, claim, sources)
