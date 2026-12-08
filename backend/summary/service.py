from ..lead_agents.service import LeadAgentService
from .agent import SummaryAgent
from .store import SummaryStore


class SummaryService(LeadAgentService):
    def __init__(self, store: SummaryStore, agent: SummaryAgent) -> None:
        super().__init__(store, agent.summarize)
