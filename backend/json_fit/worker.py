import argparse
import os
import time

from langchain_openai import ChatOpenAI

from ..main import WhatsAppSettings
from ..storage import initialize_database
from .extractor import ExtractorConfigurationError, OpenAIExtractor
from .service import JsonFitService
from .store import JsonFitStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Process the leadGEN inbox with JSON FIT")
    parser.add_argument("--once", action="store_true", help="Process at most one ready message and exit")
    options = parser.parse_args()

    settings = WhatsAppSettings.from_environment(include_openai=True)
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        parser.exit(2, "Set OPENAI_API_KEY before starting the JSON FIT worker.\n")
    model = os.environ.get("LEADGEN_JSON_FIT_MODEL", "gpt-4.1-mini")

    initialize_database(settings.db_path)
    inbox = settings.make_store()
    results = JsonFitStore(settings.db_path, settings.allowed_chats)
    extractor = OpenAIExtractor(ChatOpenAI(
        model=model,
        api_key=api_key,
        timeout=min(30.0, settings.lease_seconds / 2),
        max_retries=0,
        use_responses_api=False,
        store=False,
    ))
    service = JsonFitService(inbox, results, extractor)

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
        parser.exit(2, "OpenAI rejected the request. Check the parser model and API configuration.\n")


if __name__ == "__main__":
    main()
