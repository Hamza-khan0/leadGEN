import argparse
import os
import time

from ..main import WhatsAppSettings
from ..storage import initialize_database
from .runtime import ScraperRuntime
from .service import ScraperService
from .store import ObservationStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Execute scheduled leadGEN scraper runs")
    parser.add_argument("--once", action="store_true", help="Process at most one eligible run and exit")
    options = parser.parse_args()
    settings = WhatsAppSettings.from_environment()
    initialize_database(settings.db_path)
    service = ScraperService(
        settings.make_scheduler_store(), settings.make_coding_store(),
        ObservationStore(settings.db_path, settings.allowed_chats),
        ScraperRuntime(
            timeout=int(os.getenv("LEADGEN_SCRAPER_TIMEOUT_SECONDS", "180")),
            heartbeat_seconds=min(20, settings.scheduler_lease_seconds / 3),
        ),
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


if __name__ == "__main__":
    main()
