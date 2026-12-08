from datetime import datetime, timezone

from pydantic import ValidationError

from ..json_fit.store import JsonFitStore
from ..openai_structured import ExtractorConfigurationError, RetryExtraction
from ..storage import sqlite_connection
from ..whatsapp.contracts import OutboundMessage
from ..whatsapp.store import MessageConflict, WhatsAppStore
from .agent import PlannerAgent
from .contracts import CampaignPlan
from .store import JobClaim, PlannerStore


def confirmation_text(plan: CampaignPlan, campaign_id: str) -> str:
    schedule = plan.schedule
    source_names = ", ".join(source.reference[:200] for source in plan.sources[:8])
    if len(plan.sources) > 8:
        source_names += f" and {len(plan.sources) - 8} more"
    run_times = ", ".join(schedule.run_times_local[:12])
    if len(schedule.run_times_local) > 12:
        run_times += f" and {len(schedule.run_times_local) - 12} more"
    day_names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    days = ", ".join(day_names[day - 1] for day in schedule.weekdays)
    return (
        f"Campaign plan prepared for {plan.business_type[:200]}.\n"
        f"Sources: {source_names}\n"
        f"Schedule: {schedule.runs_per_day} per scheduled day at {run_times} "
        f"({schedule.timezone}, {days})\n"
        f"Dates: {schedule.start_date_local} through {schedule.end_date_local} inclusive\n"
        f"Lead limit: {plan.max_leads_per_run} per run\n"
        f"Campaign ID: {campaign_id}\n"
        "The campaign will be eligible to start after the schedule and scraper are ready."
    )


class PlannerService:
    def __init__(self, store: PlannerStore, fit: JsonFitStore, inbox: WhatsAppStore, agent: PlannerAgent) -> None:
        self.store = store
        self.fit = fit
        self.inbox = inbox
        self.agent = agent

    def process_next(self) -> bool:
        claim = self.store.claim()
        if claim is None:
            return False
        try:
            self._process(claim)
        except MessageConflict:
            # An expired planner lease leaves all handoff writes uncommitted.
            pass
        return True

    def _process(self, claim: JobClaim) -> None:
        source = self.fit.get(claim.inbound_id)
        if source is None:
            raise RuntimeError("Planner claim lost its JSON FIT input")
        root = self.fit.get(source.root_inbound_id)
        if root is None:
            raise RuntimeError("Planner input lost its root JSON FIT record")

        try:
            outcome = self.agent.plan(source, root, datetime.now(timezone.utc))
        except (RetryExtraction, ValidationError) as error:
            self.store.retry(claim, error.code if isinstance(error, RetryExtraction) else "invalid_model_output")
            return
        except ExtractorConfigurationError:
            self.store.retry(claim, "planner_model_configuration")
            raise

        with sqlite_connection(self.store.db_path, write=True) as connection:
            campaign_id = self.store.finish(connection, claim, outcome)
            if isinstance(outcome, str):
                self.fit.open_clarification(connection, claim.inbound_id, outcome)
                kind = "clarification"
                text = f"{outcome}\n\nStart your reply with FIT-{claim.inbound_id}, then add your answer."
            else:
                kind = "confirmation"
                if campaign_id is None:
                    raise RuntimeError("Planner committed no campaign ID for the prepared plan")
                text = confirmation_text(outcome, campaign_id)
            self.inbox.enqueue(OutboundMessage(
                inbound_id=claim.inbound_id, idempotency_key=f"planner-{claim.inbound_id}",
                kind=kind, text=text,
            ), connection=connection)
