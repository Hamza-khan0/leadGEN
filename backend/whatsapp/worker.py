import argparse
import time

from ..main import WhatsAppSettings
from ..storage import initialize_database


def main() -> None:
    parser = argparse.ArgumentParser(description="Deliver queued leadGEN replies through the WhatsApp bridge")
    parser.add_argument("--once", action="store_true", help="Try to deliver one eligible message and exit")
    options = parser.parse_args()
    settings = WhatsAppSettings.from_environment()
    delivery = settings.make_whatsapp_delivery(settings.make_store())
    if delivery.transport is None:
        parser.exit(2, "Set the WhatsApp bridge URL and token before starting the delivery worker.\n")
    initialize_database(settings.db_path)
    try:
        if options.once:
            delivery.process_next()
            return
        while True:
            if not delivery.process_next():
                time.sleep(2)
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
