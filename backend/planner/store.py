import time
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection, Row
from uuid import uuid4

from ..storage import sqlite_connection
from ..whatsapp.store import ChatNotAllowed, MessageConflict, MessageNotFound
from .contracts import (
    CampaignPlan, CampaignView, Consumer, HandoffBatch, HandoffReceipt, HandoffState, PlannerJob,
    schedule_reference,
)

CAMPAIGN_QUERY = """
SELECT plan.*, inbox.chat_id FROM campaign_plans AS plan
JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
"""


@dataclass(frozen=True)
class JobClaim:
    inbound_id: str
    token: str


class PlannerStore:
    def __init__(
        self, db_path: Path, allowed_chats: frozenset[str], *, lease_seconds: int = 120, max_attempts: int = 5,
    ) -> None:
        if lease_seconds < 1 or max_attempts < 1:
            raise ValueError("Planner lease duration and attempt limit must be positive")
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

    def claim(self) -> JobClaim | None:
        if not self.allowed_chats:
            return None

        chats = tuple(sorted(self.allowed_chats))
        chat_parameters = ", ".join("?" for _ in chats)
        with sqlite_connection(self.db_path, write=True) as connection:
            now = time.time()
            connection.execute(
                f"""
                UPDATE planner_jobs
                SET status = CASE WHEN attempts >= ? THEN 'failed' ELSE 'retry' END,
                    available_at = ?, updated_at = ?, error_code = 'planning_lease_expired',
                    claim_token = NULL, lease_until = NULL
                WHERE status = 'planning' AND lease_until <= ? AND inbound_id IN (
                    SELECT id FROM whatsapp_messages WHERE direction = 'inbound' AND chat_id IN ({chat_parameters})
                )
                """,
                (self.max_attempts, now, now, now, *chats),
            )
            row = connection.execute(
                f"""
                SELECT fit.inbound_id FROM json_fit_results AS fit
                JOIN whatsapp_messages AS inbox ON inbox.id = fit.inbound_id
                LEFT JOIN planner_jobs AS job ON job.inbound_id = fit.inbound_id
                WHERE fit.status = 'ready' AND inbox.chat_id IN ({chat_parameters})
                  AND (job.inbound_id IS NULL OR (job.status = 'retry' AND job.available_at <= ?))
                ORDER BY fit.sequence LIMIT 1
                """,
                (*chats, now),
            ).fetchone()
            if row is None:
                return None
            claim = JobClaim(inbound_id=row["inbound_id"], token=uuid4().hex)
            connection.execute(
                """
                INSERT INTO planner_jobs (
                    inbound_id, status, attempts, available_at, claim_token, lease_until, updated_at
                ) VALUES (?, 'planning', 1, ?, ?, ?, ?)
                ON CONFLICT(inbound_id) DO UPDATE SET status = 'planning', attempts = attempts + 1,
                    claim_token = excluded.claim_token, lease_until = excluded.lease_until,
                    error_code = NULL, updated_at = excluded.updated_at
                """,
                (claim.inbound_id, now, claim.token, now + self.lease_seconds, now),
            )
            return claim

    def _current(self, connection: Connection, claim: JobClaim, now: float) -> Row:
        row = connection.execute(
            """
            SELECT job.*, fit.root_inbound_id, inbox.chat_id FROM planner_jobs AS job
            JOIN json_fit_results AS fit ON fit.inbound_id = job.inbound_id
            JOIN whatsapp_messages AS inbox ON inbox.id = job.inbound_id
            WHERE job.inbound_id = ? AND job.status = 'planning'
                AND job.claim_token = ? AND job.lease_until > ?
            """,
            (claim.inbound_id, claim.token, now),
        ).fetchone()
        if row is None:
            raise MessageConflict("Planner claim is no longer current")
        self._check_chat(row["chat_id"])
        return row

    def retry(self, claim: JobClaim, error_code: str) -> None:
        with sqlite_connection(self.db_path, write=True) as connection:
            now = time.time()
            job = self._current(connection, claim, now)
            status = "retry" if job["attempts"] < self.max_attempts else "failed"
            delay = min(5 * 2 ** min(job["attempts"] - 1, 6), 300)
            connection.execute(
                """
                UPDATE planner_jobs SET status = ?, available_at = ?, updated_at = ?, error_code = ?,
                    claim_token = NULL, lease_until = NULL WHERE inbound_id = ?
                """,
                (status, now + delay, now, error_code, claim.inbound_id),
            )

    def finish(self, connection: Connection, claim: JobClaim, outcome: CampaignPlan | str) -> str | None:
        now = time.time()
        job = self._current(connection, claim, now)
        campaign_id = None
        if isinstance(outcome, CampaignPlan):
            campaign_id = job["root_inbound_id"]
            connection.execute(
                """
                INSERT INTO campaign_plans (campaign_id, inbound_id, root_inbound_id, plan_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (campaign_id, claim.inbound_id, job["root_inbound_id"], outcome.model_dump_json(), now),
            )
            connection.executemany(
                """
                INSERT INTO planner_handoffs (campaign_id, consumer, status, updated_at)
                VALUES (?, ?, 'pending', ?)
                """,
                ((campaign_id, consumer, now) for consumer in ("scheduler", "coding")),
            )
        connection.execute(
            """
            UPDATE planner_jobs SET status = ?, updated_at = ?, claim_token = NULL, lease_until = NULL
            WHERE inbound_id = ?
            """,
            ("planned" if campaign_id else "needs_clarification", now, claim.inbound_id),
        )
        return campaign_id

    def job(self, inbound_id: str) -> PlannerJob:
        with sqlite_connection(self.db_path) as connection:
            row = connection.execute(
                """
                SELECT job.*, inbox.chat_id, request.root_inbound_id, plan.campaign_id,
                    question.question, reply.inbound_id AS reply_inbound_id
                FROM planner_jobs AS job
                JOIN whatsapp_messages AS inbox ON inbox.id = job.inbound_id
                JOIN json_fit_results AS request ON request.inbound_id = job.inbound_id
                LEFT JOIN json_fit_results AS reply ON reply.parent_inbound_id = job.inbound_id
                LEFT JOIN campaign_plans AS plan ON plan.root_inbound_id = request.root_inbound_id
                LEFT JOIN json_fit_questions AS question ON question.inbound_id = job.inbound_id
                WHERE job.inbound_id = ?
                """,
                (inbound_id,),
            ).fetchone()
            if row is None:
                raise MessageNotFound("No planner job for that inbound message")
            self._check_chat(row["chat_id"])
            return PlannerJob.model_validate(dict(row))

    @staticmethod
    def _view(connection: Connection, row: Row) -> CampaignView:
        handoffs = connection.execute(
            "SELECT * FROM planner_handoffs WHERE campaign_id = ? ORDER BY consumer",
            (row["campaign_id"],),
        ).fetchall()
        return CampaignView(
            **dict(row), plan=CampaignPlan.model_validate_json(row["plan_json"]),
            handoffs=[HandoffState.model_validate(dict(item)) for item in handoffs],
        )

    def _campaign_row(self, connection: Connection, campaign_id: str) -> Row:
        row = connection.execute(CAMPAIGN_QUERY + " WHERE plan.campaign_id = ?", (campaign_id,)).fetchone()
        if row is None:
            raise MessageNotFound("Campaign plan was not found")
        self._check_chat(row["chat_id"])
        return row

    def campaign(self, campaign_id: str) -> CampaignView:
        with sqlite_connection(self.db_path) as connection:
            connection.execute("BEGIN")
            return self._view(connection, self._campaign_row(connection, campaign_id))

    def list_campaigns(
        self, after: int, limit: int, consumer: Consumer | None = None, *, chat_id: str | None = None,
    ) -> HandoffBatch:
        if chat_id is not None:
            self._check_chat(chat_id)
        chats = [chat_id] if chat_id is not None else sorted(self.allowed_chats)
        if not chats:
            return HandoffBatch(campaigns=[], next_cursor=after)
        chat_parameters = ", ".join("?" for _ in chats)
        scope = f" WHERE plan.sequence > ? AND inbox.chat_id IN ({chat_parameters})"
        args = (after, *chats)
        if consumer is not None:
            scope += """
                AND EXISTS (SELECT 1 FROM planner_handoffs AS handoff
                    WHERE handoff.campaign_id = plan.campaign_id AND handoff.consumer = ?
                      AND handoff.status = 'pending')
            """
            args += (consumer,)
        with sqlite_connection(self.db_path) as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                CAMPAIGN_QUERY + scope + " ORDER BY plan.sequence LIMIT ?", (*args, limit)
            ).fetchall()
            campaigns = [self._view(connection, row) for row in rows]
        return HandoffBatch(campaigns=campaigns, next_cursor=campaigns[-1].sequence if campaigns else after)

    def report(
        self, campaign_id: str, consumer: Consumer, receipt: HandoffReceipt,
        *, connection: Connection | None = None,
    ) -> CampaignView:
        if connection is not None:
            return self._report(connection, campaign_id, consumer, receipt)
        with sqlite_connection(self.db_path, write=True) as owned_connection:
            return self._report(owned_connection, campaign_id, consumer, receipt)

    def _report(
        self, connection: Connection, campaign_id: str, consumer: Consumer, receipt: HandoffReceipt,
    ) -> CampaignView:
        campaign = self._campaign_row(connection, campaign_id)
        view = self._view(connection, campaign)
        if view.plan.plan_version != receipt.plan_version:
            raise MessageConflict("Handoff refers to a different plan version")
        if receipt.status == "ready":
            self._verify_ready_reference(connection, campaign_id, consumer, receipt)
        current = next(handoff for handoff in view.handoffs if handoff.consumer == consumer)
        if (current.status, current.reference, current.error_code) == (
            receipt.status, receipt.reference, receipt.error_code,
        ):
            return view
        if current.status == "ready":
            raise MessageConflict("A ready handoff already has a confirmed result")
        connection.execute(
            """
            UPDATE planner_handoffs SET status = ?, reference = ?, error_code = ?, updated_at = ?
            WHERE campaign_id = ? AND consumer = ?
            """,
            (receipt.status, receipt.reference, receipt.error_code, time.time(), campaign_id, consumer),
        )
        return self._view(connection, campaign)

    @staticmethod
    def _verify_ready_reference(
        connection: Connection, campaign_id: str, consumer: Consumer, receipt: HandoffReceipt,
    ) -> None:
        if consumer == "scheduler":
            expected = schedule_reference(campaign_id, receipt.plan_version)
            if receipt.reference == expected and connection.execute(
                "SELECT 1 FROM campaign_schedules WHERE campaign_id = ? AND plan_version = ?",
                (campaign_id, receipt.plan_version),
            ).fetchone():
                return
            raise MessageConflict("Ready scheduler handoff requires the saved schedule for this campaign and plan")

        artifact = connection.execute(
            """
            SELECT 1 FROM scraper_artifacts AS artifact
            JOIN coding_jobs AS job ON job.campaign_id = artifact.campaign_id
            WHERE artifact.reference = ? AND artifact.campaign_id = ? AND artifact.plan_version = ?
              AND job.plan_version = artifact.plan_version AND job.status = 'ready'
            """,
            (receipt.reference, campaign_id, receipt.plan_version),
        ).fetchone()
        if artifact is None:
            raise MessageConflict("Ready coding handoff requires the validated scraper artifact for this campaign and plan")
