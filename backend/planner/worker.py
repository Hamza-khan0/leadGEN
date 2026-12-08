import argparse
import os
import time

from langchain_openai import ChatOpenAI

from ..json_fit.store import JsonFitStore
from ..main import WhatsAppSettings
from ..storage import initialize_database
from ..openai_structured import ExtractorConfigurationError
from .agent import OpenAIAdvisor, PlannerAgent
from .policy import PlannerPolicy
from .service import PlannerService
from .store import PlannerStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Plan leadGEN campaigns from JSON FIT requests")
    parser.add_argument("--once", action="store_true", help="Process at most one eligible request and exit")
    options = parser.parse_args()

    settings = WhatsAppSettings.from_environment(include_openai=True)
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        parser.exit(2, "Set OPENAI_API_KEY before starting the planner worker.\n")
    model = os.getenv("LEADGEN_PLANNER_MODEL", "gpt-6-sol")

    initialize_database(settings.db_path)
    inbox = settings.make_store()
    fit = JsonFitStore(settings.db_path, settings.allowed_chats)
    store = PlannerStore(
        settings.db_path, settings.allowed_chats,
        lease_seconds=settings.lease_seconds, max_attempts=settings.max_attempts,
    )
    advisor = OpenAIAdvisor(ChatOpenAI(
        model=model, api_key=api_key, timeout=min(30.0, settings.lease_seconds / 2),
        max_retries=0, use_responses_api=False, store=False,
    ))
    service = PlannerService(store, fit, inbox, PlannerAgent(advisor, PlannerPolicy.from_environment()))

    try:
        if options.once:
            service.process_next()
            return
        while True:
            if not service.process_next():
                time.sleep(2)
    except KeyboardInterrupt:
        return
    except ExtractorConfigurationError:
        parser.exit(2, "OpenAI rejected the request. Check the planner model and API configuration.\n")


if __name__ == "__main__":
    main()
