import logging
from datetime import datetime
from threading import Lock

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from ..planner.contracts import HandoffReceipt
from ..planner.store import PlannerStore
from ..storage import sqlite_connection
from ..whatsapp.store import MessageConflict
from .store import SchedulerStore

logger = logging.getLogger(__name__)


class SchedulerService:
    def __init__(self, planner: PlannerStore, schedules: SchedulerStore) -> None:
        self.planner = planner
        self.schedules = schedules

    def reconcile(self) -> dict[str, datetime | None]:
        self.schedules.sweep()
        cursor = 0
        while True:
            batch = self.planner.list_campaigns(cursor, 100, "scheduler")
            for campaign in batch.campaigns:
                try:
                    with sqlite_connection(self.schedules.db_path, write=True) as connection:
                        reference = self.schedules.stage(campaign, connection=connection)
                        self.planner.report(campaign.campaign_id, "scheduler", HandoffReceipt(
                            plan_version=campaign.plan.plan_version, status="ready", reference=reference,
                        ), connection=connection)
                except MessageConflict:
                    logger.warning("Schedule handoff changed for campaign %s", campaign.campaign_id)
            if len(batch.campaigns) < 100:
                break
            cursor = batch.next_cursor

        return {
            campaign_id: self.schedules.advance(campaign_id)
            for campaign_id in self.schedules.unfinished_campaigns()
        }


class SchedulerEngine:
    """Own the in-memory timers while SQLite remains the source of truth."""

    def __init__(self, service: SchedulerService, *, poll_seconds: float = 2.0) -> None:
        if poll_seconds <= 0:
            raise ValueError("Scheduler poll interval must be positive")
        self.service = service
        self.poll_seconds = poll_seconds
        self.scheduler = BackgroundScheduler(timezone="UTC")
        self._lock = Lock()

    def start(self) -> None:
        self.scheduler.start(paused=True)
        try:
            self.reconcile()
            self.scheduler.add_job(
                self.reconcile, IntervalTrigger(seconds=self.poll_seconds, timezone="UTC"),
                id="reconcile-campaigns", max_instances=1, coalesce=True, misfire_grace_time=None,
            )
            self.scheduler.resume()
        except BaseException:
            self.scheduler.shutdown()
            raise

    def shutdown(self) -> None:
        self.scheduler.shutdown(wait=True)

    def reconcile(self) -> None:
        with self._lock:
            for campaign_id, next_slot in self.service.reconcile().items():
                self._arm(campaign_id, next_slot)

    def _wake(self, campaign_id: str) -> None:
        with self._lock:
            next_slot = self.service.schedules.advance(campaign_id)
            self._arm(campaign_id, next_slot)

    def _arm(self, campaign_id: str, next_slot: datetime | None) -> None:
        if next_slot is None:
            return

        # APScheduler removes each DateTrigger job itself after dispatch.
        job_id = f"campaign:{campaign_id}:{next_slot.isoformat()}"
        if self.scheduler.get_job(job_id) is None:
            self.scheduler.add_job(
                self._wake, DateTrigger(run_date=next_slot), args=[campaign_id],
                id=job_id, misfire_grace_time=None,
            )
