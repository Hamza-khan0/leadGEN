import argparse
import time

from ..leads.store import LeadStore
from ..main import WhatsAppSettings
from ..storage import initialize_database


def main() -> None:
    parser = argparse.ArgumentParser(description="Package lead details and reviewable drafts for the WhatsApp outbox")
    parser.add_argument("--once", action="store_true", help="Ingest one batch per chat, forward at most one lead, and package at most one ready job")
    options = parser.parse_args()
    settings = WhatsAppSettings.from_environment()
    initialize_database(settings.db_path)
    store = settings.make_packaging_store()
    leads = LeadStore(store)
    try:
        while True:
            ingested = leads.ingest()
            forwarded = leads.forward_next()
            packaged = store.process_next()
            if options.once:
                return
            if not (ingested or forwarded or packaged):
                time.sleep(2)
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
