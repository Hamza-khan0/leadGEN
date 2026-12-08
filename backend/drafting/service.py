from ..lead_agents.service import LeadAgentService
from .agent import DraftingAgent
from .store import DraftingStore


class DraftingService(LeadAgentService):
    def __init__(self, store: DraftingStore, agent: DraftingAgent) -> None:
        super().__init__(store, agent.draft)
