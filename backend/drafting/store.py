from sqlite3 import Connection

from ..lead_agents.store import LeadAgentStore
from .contracts import DraftingJob, DraftingPage, DraftingRequest, DraftingSetting, DraftingSubmission, GroundedDraft


class DraftingStore(LeadAgentStore[DraftingJob, DraftingSubmission, DraftingPage, DraftingSetting]):
    agent = "drafting"
    result_field = "draft"
    job_model = DraftingJob
    submission_model = DraftingSubmission
    page_model = DraftingPage
    setting_model = DraftingSetting
    result_model = GroundedDraft

    def submit(
        self, request: DraftingRequest, *, connection: Connection | None = None,
    ) -> DraftingSubmission:
        return super().submit(request, context_json=request.context.model_dump_json(), connection=connection)
