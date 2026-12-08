from pydantic import ValidationError

from ..openai_structured import ExtractorConfigurationError, RetryExtraction
from ..planner.contracts import HandoffReceipt
from ..planner.store import PlannerStore
from ..storage import sqlite_connection
from ..whatsapp.store import MessageConflict
from .agent import CodingAgent
from .contracts import Engine, JobStatus
from .store import CodingClaim, CodingStore
from .templates import PreparationError, RegistrySnapshot, TemplateRegistry


class CodingService:
    def __init__(
        self, planner: PlannerStore, store: CodingStore, registry: TemplateRegistry, agent: CodingAgent,
        *, engines: frozenset[Engine] | None = None,
    ) -> None:
        self.planner = planner
        self.store = store
        self.registry = registry
        self.agent = agent
        self.engines = engines

    def process_next(self) -> bool:
        snapshot = self.registry.scan()
        engine_key = ",".join(sorted(self.engines or ())) if self.engines is not None else "all"
        claim = self.store.claim(f"{snapshot.fingerprint}:{engine_key}")
        if claim is None:
            return False
        try:
            self._process(claim, snapshot)
        except MessageConflict:
            # A lost lease or a competing handoff rolls back the artifact and job transition.
            pass
        return True

    def _process(self, claim: CodingClaim, snapshot: RegistrySnapshot) -> None:
        if claim.attempts > self.store.max_attempts:
            self._transition(claim, "failed", "preparation_lease_expired")
            return

        campaign = self.planner.campaign(claim.campaign_id)
        candidates = snapshot.candidates(campaign.plan)
        if not candidates:
            error = "no_compatible_template" if snapshot.templates else "no_available_templates"
            self._transition(claim, "waiting_for_templates", error)
            return

        if self.engines is not None:
            candidates = {engine: candidate for engine, candidate in candidates.items() if engine in self.engines}
            if not candidates:
                self._transition(claim, "waiting_for_templates", "browser_engine_unavailable")
                return

        try:
            artifact = self.agent.prepare(campaign, candidates)
        except (RetryExtraction, ValidationError) as error:
            code = error.code if isinstance(error, RetryExtraction) else "invalid_model_output"
            self._retry_or_fail(claim, code)
            return
        except ExtractorConfigurationError:
            self._retry_or_fail(claim, "coding_model_configuration")
            raise
        except PreparationError as error:
            if error.code == "invalid_model_selection":
                self._retry_or_fail(claim, error.code)
            else:
                self._transition(claim, "failed", error.code)
            return

        with sqlite_connection(self.store.db_path, write=True) as connection:
            self.store.save(connection, claim, artifact)
            self.planner.report(claim.campaign_id, "coding", HandoffReceipt(
                plan_version=claim.plan_version, status="ready", reference=artifact.reference,
            ), connection=connection)

    def _retry_or_fail(self, claim: CodingClaim, code: str) -> None:
        self._transition(claim, "retry" if claim.attempts < self.store.max_attempts else "failed", code)

    def _transition(self, claim: CodingClaim, status: JobStatus, code: str) -> None:
        with sqlite_connection(self.store.db_path, write=True) as connection:
            self.store.transition(connection, claim, status, code)
            if status == "failed":
                self.planner.report(claim.campaign_id, "coding", HandoffReceipt(
                    plan_version=claim.plan_version, status="failed", error_code=code,
                ), connection=connection)
