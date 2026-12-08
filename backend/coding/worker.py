import argparse
import os
import time
from pathlib import Path

from langchain_openai import ChatOpenAI

from ..main import WhatsAppSettings
from ..storage import initialize_database
from ..openai_structured import ExtractorConfigurationError
from ..planner.store import PlannerStore
from .agent import CodingAgent, OpenAICodingAdvisor
from .contracts import Engine
from .service import CodingService
from .templates import TemplateRegistry


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare validated leadGEN scraper artifacts")
    parser.add_argument("--once", action="store_true", help="Process at most one eligible handoff and exit")
    options = parser.parse_args()
    settings = WhatsAppSettings.from_environment(include_openai=True)
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        parser.exit(2, "Set OPENAI_API_KEY before starting the coding worker.\n")

    initialize_database(settings.db_path)
    planner = PlannerStore(settings.db_path, settings.allowed_chats)
    store = settings.make_coding_store()
    model = os.getenv("LEADGEN_CODING_MODEL", "gpt-6.1-terra")
    advisor = OpenAICodingAdvisor(ChatOpenAI(
        model=model, api_key=key, timeout=min(30.0, settings.coding_lease_seconds / 2),
        reasoning_effort="medium" if model == "gpt-6.1-terra" else None,
        max_retries=0, use_responses_api=False, store=False,
    ))
    engines: set[Engine] = {"playwright"}
    driver = os.getenv("LEADGEN_SELENIUM_DRIVER")
    if driver and Path(driver).is_file():
        engines.add("selenium")
    service = CodingService(
        planner, store, TemplateRegistry(settings.coding_template_directory),
        CodingAgent(advisor, smoke_timeout=min(8.0, settings.coding_lease_seconds / 4)),
        engines=frozenset(engines),
    )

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
        parser.exit(2, "OpenAI rejected the request. Check the coding model and API configuration.\n")


if __name__ == "__main__":
    main()
