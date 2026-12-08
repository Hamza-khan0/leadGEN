import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import Connection, Row
from uuid import uuid4

from ..campaign_calendar import iter_slots
from ..planner.contracts import CampaignPlan, CampaignView, schedule_reference
from ..planner.policy import resolve_timezone
from ..storage import sqlite_connection
from ..whatsapp.store import ChatNotAllowed, MessageConflict, MessageNotFound
from .contracts import RunBatch, RunClaim, RunResult, RunView, ScheduleView

SCHEDULE_QUERY = """
SELECT schedule.*, plan.plan_json, inbox.chat_id,
    timing.status AS timing_status, timing.reference AS timing_reference, timing.updated_at AS timing_ready_at,
    coding.status AS coding_status, coding.updated_at AS coding_ready_at,
    CASE WHEN coding_job.campaign_id IS NOT NULL THEN artifact.reference END AS scraper_reference
FROM campaign_schedules AS schedule
JOIN campaign_plans AS plan ON plan.campaign_id = schedule.campaign_id
JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
JOIN planner_handoffs AS timing ON timing.campaign_id = schedule.campaign_id AND timing.consumer = 'scheduler'
JOIN planner_handoffs AS coding ON coding.campaign_id = schedule.campaign_id AND coding.consumer = 'coding'
LEFT JOIN scraper_artifacts AS artifact ON artifact.reference = coding.reference
    AND artifact.campaign_id = schedule.campaign_id AND artifact.plan_version = schedule.plan_version
LEFT JOIN coding_jobs AS coding_job ON coding_job.campaign_id = artifact.campaign_id
    AND coding_job.plan_version = artifact.plan_version AND coding_job.status = 'ready'
"""
RUN_QUERY = """
SELECT run.*, plan.plan_json, inbox.chat_id, schedule.end_at
FROM scraper_runs AS run
JOIN campaign_schedules AS schedule ON schedule.campaign_id = run.campaign_id
JOIN campaign_plans AS plan ON plan.campaign_id = run.campaign_id
JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SchedulerStore:
    def __init__(
        self, db_path: Path, allowed_chats: frozenset[str], *, lease_seconds: int = 120, max_attempts: int = 3,
    ) -> None:
        if lease_seconds < 1 or max_attempts < 1:
            raise ValueError("Scheduler lease duration and attempt limit must be positive")
        self.db_path = db_path
        self.allowed_chats = allowed_chats
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts

    def initialize(self, migration: Path) -> None:
        with sqlite_connection(self.db_path) as connection:
            connection.executescript(migration.read_text(encoding="utf-8"))

    def _check_chat(self, chat_id: str) -> None:
        if chat_id not in self.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")

    def stage(self, campaign: CampaignView, *, connection: Connection | None = None) -> str:
        self._check_chat(campaign.chat_id)
        version = campaign.plan.plan_version
        scope = nullcontext(connection) if connection is not None else sqlite_connection(self.db_path, write=True)
        with scope as connection:
            now = utc_now().timestamp()
            connection.execute(
                """
                INSERT INTO campaign_schedules (campaign_id, plan_version, status, end_at, created_at, updated_at)
                VALUES (?, ?, 'staged', ?, ?, ?)
                ON CONFLICT(campaign_id) DO NOTHING
                """,
                (campaign.campaign_id, version, campaign.plan.schedule.end_at_utc.timestamp(), now, now),
            )
            row = self._schedule_row(connection, campaign.campaign_id)
            if row["plan_version"] != version:
                raise MessageConflict("A schedule already exists for another plan version")
        return schedule_reference(campaign.campaign_id, version)

    def _schedule_row(self, connection: Connection, campaign_id: str) -> Row:
        row = connection.execute(
            SCHEDULE_QUERY + " WHERE schedule.campaign_id = ?", (campaign_id,),
        ).fetchone()
        if row is None:
            raise MessageNotFound("Campaign schedule was not found")
        self._check_chat(row["chat_id"])
        return row

    def schedule(self, campaign_id: str) -> ScheduleView:
        with sqlite_connection(self.db_path) as connection:
            return ScheduleView.model_validate(dict(self._schedule_row(connection, campaign_id)))

    def unfinished_campaigns(self) -> list[str]:
        if not self.allowed_chats:
            return []
        parameters = ", ".join("?" for _ in self.allowed_chats)
        with sqlite_connection(self.db_path) as connection:
            rows = connection.execute(
                SCHEDULE_QUERY + f" WHERE schedule.status <> 'completed' AND inbox.chat_id IN ({parameters})",
                tuple(sorted(self.allowed_chats)),
            ).fetchall()
        return [row["campaign_id"] for row in rows]

    @staticmethod
    def _update_schedule(
        connection: Connection, row: Row, status: str, next_slot: datetime | None,
        activated_at: float | None, now: float,
    ) -> datetime | None:
        next_epoch = next_slot.timestamp() if next_slot is not None else None
        if (status, next_epoch, activated_at) != (row["status"], row["next_run_at"], row["activated_at"]):
            connection.execute(
                """
                UPDATE campaign_schedules SET status = ?, next_run_at = ?, activated_at = ?, updated_at = ?
                WHERE campaign_id = ?
                """,
                (status, next_epoch, activated_at, now, row["campaign_id"]),
            )
        return next_slot

    def _sweep_runs(self, connection: Connection, now: float) -> None:
        if not self.allowed_chats:
            return
        chats = tuple(sorted(self.allowed_chats))
        parameters = ", ".join("?" for _ in chats)
        scope = f""" AND campaign_id IN (
            SELECT plan.campaign_id FROM campaign_plans AS plan
            JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
            WHERE inbox.chat_id IN ({parameters})
        )"""
        connection.execute(
            """
            UPDATE scraper_runs SET status = 'failed', claim_token = NULL, lease_until = NULL,
                error_code = 'run_lease_expired', result_json = NULL, updated_at = ?
            WHERE status = 'running' AND lease_until <= ?
            """ + scope,
            (now, now, *chats),
        )
        connection.execute(
            """
            UPDATE scraper_runs SET status = 'skipped', claim_token = NULL, lease_until = NULL,
                error_code = 'campaign_window_ended', result_json = NULL, updated_at = ?
            WHERE status = 'queued' AND campaign_id IN (
                SELECT campaign_id FROM campaign_schedules WHERE end_at <= ?
            )
            """ + scope,
            (now, now, *chats),
        )

    def sweep(self) -> None:
        with sqlite_connection(self.db_path, write=True) as connection:
            self._sweep_runs(connection, utc_now().timestamp())

    def advance(self, campaign_id: str, now: datetime | None = None) -> datetime | None:
        with sqlite_connection(self.db_path, write=True) as connection:
            now = utc_now() if now is None else now
            epoch = now.timestamp()
            row = self._schedule_row(connection, campaign_id)
            if row["status"] == "completed":
                return None
            activated_at = row["activated_at"]
            if epoch >= row["end_at"]:
                self._sweep_runs(connection, epoch)
                return self._update_schedule(connection, row, "completed", None, activated_at, epoch)

            reference = schedule_reference(campaign_id, row["plan_version"])
            if (row["timing_status"] != "ready" or row["timing_reference"] != reference
                    or row["coding_status"] != "ready" or not row["scraper_reference"]):
                status = "blocked" if row["coding_status"] == "failed" or row["timing_status"] == "failed" else "staged"
                return self._update_schedule(connection, row, status, None, activated_at, epoch)

            if row["next_run_at"] is not None and row["next_run_at"] > epoch:
                return datetime.fromtimestamp(row["next_run_at"], timezone.utc)

            schedule = CampaignPlan.model_validate_json(row["plan_json"]).schedule
            _, zone = resolve_timezone(schedule.timezone)
            if activated_at is None:
                activated_at = max(row["timing_ready_at"], row["coding_ready_at"])
            cutoff = row["next_run_at"] if row["next_run_at"] is not None else max(
                activated_at, schedule.first_run_at_utc.timestamp(),
            )
            slots = iter_slots(
                schedule.start_date_local, schedule.end_date_local, schedule.weekdays,
                schedule.run_times_local, zone,
                datetime.fromtimestamp(cutoff, timezone.utc) - timedelta(microseconds=1),
            )
            next_slot = next(slots, None)
            latest_due = None
            coalesced = 0
            while next_slot is not None and next_slot <= now:
                if latest_due is not None:
                    coalesced += 1
                latest_due = next_slot
                next_slot = next(slots, None)

            if latest_due is not None:
                self._sweep_runs(connection, epoch)
                self._record_slot(connection, row, latest_due.timestamp(), coalesced, epoch)
            return self._update_schedule(
                connection, row, "active" if next_slot is not None else "completed",
                next_slot, activated_at, epoch,
            )

    @staticmethod
    def _record_slot(connection: Connection, row: Row, due: float, coalesced: int, now: float) -> None:
        in_flight = connection.execute(
            "SELECT 1 FROM scraper_runs WHERE campaign_id = ? AND status IN ('queued','running')",
            (row["campaign_id"],),
        ).fetchone()
        connection.execute(
            """
            INSERT INTO scraper_runs (
                id, campaign_id, plan_version, scraper_reference, scheduled_at, status, available_at,
                coalesced_slots, error_code, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(campaign_id, plan_version, scheduled_at) DO NOTHING
            """,
            (uuid4().hex, row["campaign_id"], row["plan_version"], row["scraper_reference"], due,
             "skipped" if in_flight else "queued", now, coalesced,
             "previous_run_in_flight" if in_flight else None, now, now),
        )

    @staticmethod
    def _view(row: Row) -> RunView:
        result = json.loads(row["result_json"]) if row["result_json"] else {}
        return RunView(**dict(row), counts=result.get("counts"))

    def _run_row(self, connection: Connection, run_id: str) -> Row:
        row = connection.execute(RUN_QUERY + " WHERE run.id = ?", (run_id,)).fetchone()
        if row is None:
            raise MessageNotFound("Scraper run was not found")
        self._check_chat(row["chat_id"])
        return row

    def run(self, run_id: str) -> RunView:
        with sqlite_connection(self.db_path) as connection:
            return self._view(self._run_row(connection, run_id))

    def list_runs(self, after: int, limit: int, campaign_id: str | None = None) -> RunBatch:
        if not self.allowed_chats:
            return RunBatch(runs=[], next_cursor=after)
        parameters = ", ".join("?" for _ in self.allowed_chats)
        clause = f" WHERE run.sequence > ? AND inbox.chat_id IN ({parameters})"
        arguments = (after, *sorted(self.allowed_chats))
        with sqlite_connection(self.db_path) as connection:
            if campaign_id is not None:
                self._schedule_row(connection, campaign_id)
                clause += " AND run.campaign_id = ?"
                arguments += (campaign_id,)
            rows = connection.execute(
                RUN_QUERY + clause + " ORDER BY run.sequence LIMIT ?", (*arguments, limit),
            ).fetchall()
        runs = [self._view(row) for row in rows]
        return RunBatch(runs=runs, next_cursor=runs[-1].sequence if runs else after)

    def claim(self) -> RunClaim | None:
        if not self.allowed_chats:
            return None
        parameters = ", ".join("?" for _ in self.allowed_chats)
        with sqlite_connection(self.db_path, write=True) as connection:
            now = utc_now().timestamp()
            self._sweep_runs(connection, now)
            row = connection.execute(
                RUN_QUERY + f"""
                WHERE run.status = 'queued' AND run.available_at <= ? AND schedule.end_at > ?
                    AND inbox.chat_id IN ({parameters})
                    AND EXISTS (
                        SELECT 1 FROM scraper_artifacts AS artifact
                        JOIN coding_jobs AS job ON job.campaign_id = artifact.campaign_id
                            AND job.plan_version = artifact.plan_version AND job.status = 'ready'
                        JOIN planner_handoffs AS handoff ON handoff.campaign_id = artifact.campaign_id
                            AND handoff.consumer = 'coding' AND handoff.status = 'ready'
                            AND handoff.reference = artifact.reference
                        WHERE artifact.reference = run.scraper_reference
                            AND artifact.campaign_id = run.campaign_id AND artifact.plan_version = run.plan_version
                    )
                ORDER BY run.scheduled_at, run.sequence LIMIT 1
                """,
                (now, now, *sorted(self.allowed_chats)),
            ).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            expires_at = now + self.lease_seconds
            connection.execute(
                """
                UPDATE scraper_runs SET status = 'running', attempts = attempts + 1, claim_token = ?,
                    lease_until = ?, error_code = NULL, result_json = NULL, updated_at = ? WHERE id = ?
                """,
                (token, expires_at, now, row["id"]),
            )
            return RunClaim(
                run=self._view(self._run_row(connection, row["id"])),
                plan=CampaignPlan.model_validate_json(row["plan_json"]),
                claim_token=token,
                lease_expires_at=expires_at,
            )

    @staticmethod
    def _verify_live_claim(row: Row, token: str, now: float) -> None:
        if row["status"] != "running" or row["claim_token"] != token or row["lease_until"] <= now:
            raise MessageConflict("Scraper run claim is no longer current")

    def heartbeat(self, run_id: str, token: str) -> datetime:
        with sqlite_connection(self.db_path, write=True) as connection:
            now = utc_now().timestamp()
            row = self._run_row(connection, run_id)
            self._verify_live_claim(row, token, now)
            expires = now + self.lease_seconds
            connection.execute(
                "UPDATE scraper_runs SET lease_until = ?, updated_at = ? WHERE id = ?",
                (expires, now, run_id),
            )
        return datetime.fromtimestamp(expires, timezone.utc)

    def report(
        self, run_id: str, result: RunResult, *, connection: Connection | None = None,
    ) -> RunView:
        if connection is not None:
            return self._report(connection, run_id, result)
        with sqlite_connection(self.db_path, write=True) as owned_connection:
            return self._report(owned_connection, run_id, result)

    def _report(self, connection: Connection, run_id: str, result: RunResult) -> RunView:
        now = utc_now().timestamp()
        row = self._run_row(connection, run_id)
        payload = result.model_dump_json(exclude={"claim_token"})
        if row["claim_token"] == result.claim_token and row["result_json"] == payload:
            return self._view(row)
        self._verify_live_claim(row, result.claim_token, now)
        status = result.outcome
        available_at = now
        if status == "retry":
            available_at += min(5 * 2 ** min(row["attempts"] - 1, 6), 300)
            status = "queued" if row["attempts"] < self.max_attempts and available_at < row["end_at"] else "failed"
        connection.execute(
            """
            UPDATE scraper_runs SET status = ?, result_json = ?, error_code = ?, lease_until = NULL,
                available_at = ?, updated_at = ? WHERE id = ?
            """,
            (status, payload, result.error_code, available_at, now, run_id),
        )
        return self._view(self._run_row(connection, run_id))
