import argparse
import os
import time

from ..lead_agents.model import LeadTextChat
from ..main import WhatsAppSettings
from ..openai_structured import ExtractorConfigurationError
from ..storage import initialize_database
from .agent import DraftingAgent, OpenAIDraftingAdvisor
from .service import DraftingService


def main() -> None:
    parser = argparse.ArgumentParser(description="Draft reviewable replies for queued leadGEN leads")
    parser.add_argument("--once", action="store_true", help="Process at most one eligible drafting job and exit")
    options = parser.parse_args()
    settings = WhatsAppSettings.from_environment(include_openai=True)
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        parser.exit(2, "Set OPENAI_API_KEY before starting the drafting worker.\n")

    initialize_database(settings.db_path)
    store = settings.make_drafting_store()
    advisor = OpenAIDraftingAdvisor(LeadTextChat(
        model=os.getenv("LEADGEN_DRAFTING_MODEL"),
        api_key=key, timeout=min(30.0, store.lease_seconds / 2),
    ))
    service = DraftingService(store, DraftingAgent(advisor))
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
        parser.exit(2, "OpenAI rejected the request. Check the drafting model and API configuration.\n")


if __name__ == "__main__":
    main()
