import time
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from sqlite3 import Connection, Row
from uuid import uuid4

from ..storage import sqlite_connection
from ..whatsapp.store import ChatNotAllowed, MessageConflict, MessageNotFound
from .artifact import PreparedArtifact
from .contracts import CodingJob, JobStatus, ScraperArtifact, ScraperConfig

JOB_QUERY = """
SELECT job.*, inbox.chat_id, artifact.reference AS artifact_reference
FROM coding_jobs AS job
JOIN campaign_plans AS plan ON plan.campaign_id = job.campaign_id
JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
LEFT JOIN scraper_artifacts AS artifact ON artifact.campaign_id = job.campaign_id
"""


@dataclass(frozen=True)
class CodingClaim:
    campaign_id: str
    plan_version: int
    token: str
    attempts: int


class CodingStore:
    def __init__(
        self, db_path: Path, allowed_chats: frozenset[str], *, lease_seconds: int = 120, max_attempts: int = 3,
    ) -> None:
        if lease_seconds < 1 or max_attempts < 1:
            raise ValueError("Coding lease duration and attempt limit must be positive")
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

    def claim(self, fingerprint: str) -> CodingClaim | None:
        if not self.allowed_chats:
            return None
        parameters = ", ".join("?" for _ in self.allowed_chats)
        with sqlite_connection(self.db_path, write=True) as connection:
            now = time.time()
            row = connection.execute(
                f"""
                SELECT plan.campaign_id, json_extract(plan.plan_json, '$.plan_version') AS plan_version,
                    job.attempts, job.registry_fingerprint
                FROM campaign_plans AS plan
                JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
                JOIN planner_handoffs AS handoff ON handoff.campaign_id = plan.campaign_id
                     AND handoff.consumer = 'coding'
                LEFT JOIN coding_jobs AS job ON job.campaign_id = plan.campaign_id
                WHERE inbox.chat_id IN ({parameters}) AND handoff.status IN ('pending','failed')
                  AND (job.campaign_id IS NULL
                    OR (job.status = 'retry' AND job.available_at <= ?)
                    OR (job.status = 'preparing' AND job.lease_until <= ?)
                    OR (job.status IN ('waiting_for_templates','failed') AND job.registry_fingerprint <> ?))
                ORDER BY plan.sequence LIMIT 1
                """,
                (*sorted(self.allowed_chats), now, now, fingerprint),
            ).fetchone()
            if row is None:
                return None

            version = row["plan_version"]
            attempts = row["attempts"] + 1 if row["attempts"] and row["registry_fingerprint"] == fingerprint else 1
            token = uuid4().hex
            connection.execute(
                """
                INSERT INTO coding_jobs (campaign_id, plan_version, status, attempts, available_at,
                    registry_fingerprint, claim_token, lease_until, updated_at)
                VALUES (?, ?, 'preparing', ?, ?, ?, ?, ?, ?)
                ON CONFLICT(campaign_id) DO UPDATE SET status = excluded.status,
                    attempts = excluded.attempts, available_at = excluded.available_at,
                    registry_fingerprint = excluded.registry_fingerprint, claim_token = excluded.claim_token,
                    lease_until = excluded.lease_until, updated_at = excluded.updated_at, error_code = NULL
                """,
                (row["campaign_id"], version, attempts, now, fingerprint, token, now + self.lease_seconds, now),
            )
            return CodingClaim(row["campaign_id"], version, token, attempts)

    def _job_row(self, connection: Connection, campaign_id: str) -> Row:
        row = connection.execute(JOB_QUERY + " WHERE job.campaign_id = ?", (campaign_id,)).fetchone()
        if row is None:
            raise MessageNotFound("Coding job was not found")
        self._check_chat(row["chat_id"])
        return row

    def job(self, campaign_id: str) -> CodingJob:
        with sqlite_connection(self.db_path) as connection:
            return CodingJob.model_validate(dict(self._job_row(connection, campaign_id)))

    def _require_claim(self, connection: Connection, claim: CodingClaim, now: float) -> None:
        job = self._job_row(connection, claim.campaign_id)
        if job["status"] != "preparing" or job["claim_token"] != claim.token or job["lease_until"] <= now:
            raise MessageConflict("Coding claim is no longer current")

    def transition(
        self, connection: Connection, claim: CodingClaim, status: JobStatus, error_code: str | None = None,
    ) -> None:
        now = time.time()
        self._require_claim(connection, claim, now)
        delay = min(5 * 2 ** min(claim.attempts - 1, 6), 300) if status == "retry" else 0
        connection.execute(
            """
            UPDATE coding_jobs SET status = ?, available_at = ?, claim_token = NULL, lease_until = NULL,
                error_code = ?, updated_at = ? WHERE campaign_id = ?
            """,
            (status, now + delay, error_code, now, claim.campaign_id),
        )

    def save(self, connection: Connection, claim: CodingClaim, artifact: PreparedArtifact) -> None:
        if (artifact.config.campaign_id, artifact.config.plan_version) != (claim.campaign_id, claim.plan_version):
            raise MessageConflict("Scraper artifact belongs to a different plan")
        self.transition(connection, claim, "ready")
        connection.execute(
            """
            INSERT INTO scraper_artifacts (
                reference, campaign_id, plan_version, engine, template_revision, script_sha256,
                config_json, script, smoke_observation_count, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (artifact.reference, claim.campaign_id, claim.plan_version, artifact.config.engine,
             artifact.template_revision, artifact.script_sha256, artifact.config.model_dump_json(),
             artifact.script, artifact.smoke_observation_count, time.time()),
        )

    def retry(self, campaign_id: str) -> CodingJob:
        with sqlite_connection(self.db_path, write=True) as connection:
            job = self._job_row(connection, campaign_id)
            if job["status"] == "retry":
                return CodingJob.model_validate(dict(job))
            if job["status"] not in {"failed", "waiting_for_templates"}:
                raise MessageConflict("Only failed or waiting coding jobs can be retried")
            now = time.time()
            connection.execute(
                """
                UPDATE coding_jobs SET status = 'retry', attempts = 0, available_at = ?,
                    error_code = NULL, updated_at = ? WHERE campaign_id = ?
                """,
                (now, now, campaign_id),
            )
            return CodingJob.model_validate(dict(self._job_row(connection, campaign_id)))

    def artifact(self, reference: str) -> ScraperArtifact:
        with sqlite_connection(self.db_path) as connection:
            row = connection.execute(
                """
                SELECT artifact.*, inbox.chat_id FROM scraper_artifacts AS artifact
                JOIN campaign_plans AS plan ON plan.campaign_id = artifact.campaign_id
                JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
                WHERE artifact.reference = ?
                """,
                (reference,),
            ).fetchone()
        if row is None:
            raise MessageNotFound("Scraper artifact was not found")
        self._check_chat(row["chat_id"])
        if sha256(row["script"].encode("utf-8")).hexdigest() != row["script_sha256"]:
            raise MessageConflict("Scraper artifact failed its integrity check")
        return ScraperArtifact(**dict(row), config=ScraperConfig.model_validate_json(row["config_json"]))
