import argparse
import logging
import os
from threading import Event

from ..main import WhatsAppSettings
from ..storage import initialize_database
from ..planner.store import PlannerStore
from .service import SchedulerEngine, SchedulerService


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the leadGEN APScheduler worker")
    parser.add_argument("--once", action="store_true", help="Reconcile schedules and due runs once, then exit")
    options = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    settings = WhatsAppSettings.from_environment()

    initialize_database(settings.db_path)
    planner = PlannerStore(settings.db_path, settings.allowed_chats)
    schedules = settings.make_scheduler_store()
    service = SchedulerService(planner, schedules)
    if options.once:
        service.reconcile()
        return

    engine = SchedulerEngine(service, poll_seconds=float(os.getenv("LEADGEN_SCHEDULER_POLL_SECONDS", "2")))
    engine.start()
    try:
        Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        engine.shutdown()


if __name__ == "__main__":
    main()
