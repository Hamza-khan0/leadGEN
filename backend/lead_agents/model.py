from datetime import date, datetime, timezone
from functools import lru_cache

from langchain_core.runnables import RunnableLambda
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

NANO_SHUTDOWN_DATE = date(2026, 12, 11)


class LeadTextChat:
    """Resolve the low-cost default when a lead request is sent."""

    def __init__(self, model: str | None, *, api_key: str, timeout: float) -> None:
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def with_structured_output(self, schema: type[BaseModel], **options) -> RunnableLambda:
        @lru_cache(maxsize=2)
        def bind(model: str):
            effort = None
            if model == "gpt-5-nano" or model.startswith("gpt-5-nano-"):
                effort = "minimal"
            elif model == "gpt-6-luna" or model.startswith("gpt-6-luna-"):
                effort = "none"

            return ChatOpenAI(
                model=model, api_key=self.api_key, timeout=self.timeout, reasoning_effort=effort,
                max_retries=0, use_responses_api=False, store=False,
            ).with_structured_output(schema, **options)

        def invoke(messages):
            today = datetime.now(timezone.utc).date()
            model = self.model or ("gpt-5-nano" if today < NANO_SHUTDOWN_DATE else "gpt-6-luna")
            return bind(model).invoke(messages)

        return RunnableLambda(invoke)
