from ..lead_agents.store import LeadAgentClaim, LeadAgentStore
from .contracts import GroundedSummary, SummaryJob, SummaryPage, SummarySetting, SummarySubmission

SummaryClaim = LeadAgentClaim


class SummaryStore(LeadAgentStore[SummaryJob, SummarySubmission, SummaryPage, SummarySetting]):
    agent = "summary"
    result_field = "summary"
    job_model = SummaryJob
    submission_model = SummarySubmission
    page_model = SummaryPage
    setting_model = SummarySetting
    result_model = GroundedSummary
