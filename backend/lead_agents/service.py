from collections.abc import Callable

from pydantic import BaseModel, ValidationError

from ..openai_structured import ExtractorConfigurationError, RetryExtraction
from ..whatsapp.store import MessageConflict
from .store import LeadAgentClaim, LeadAgentStore


class LeadAgentService:
    def __init__(self, store: LeadAgentStore, generate: Callable[[LeadAgentClaim], BaseModel]) -> None:
        self.store = store
        self.generate = generate

    def process_next(self) -> bool:
        claim = self.store.claim()
        if claim is None:
            return False
        try:
            self._process(claim)
        except MessageConflict:
            # The current lease holder owns the result.
            pass
        return True

    def _process(self, claim: LeadAgentClaim) -> None:
        try:
            output = self.generate(claim)
        except (RetryExtraction, ValidationError) as error:
            code = error.code if isinstance(error, RetryExtraction) else f"invalid_{self.store.agent}_output"
            self.store.resolve(claim, error_code=code)
        except ExtractorConfigurationError:
            self.store.resolve(claim, error_code=f"{self.store.agent}_model_configuration")
            raise
        else:
            self.store.resolve(claim, output=output)
