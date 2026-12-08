import json
import time
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection, Row
from typing import Generic, Literal, TypeVar
from uuid import uuid4

from pydantic import BaseModel

from ..coding.contracts import LeadObservation
from ..planner.contracts import CampaignPlan
from ..storage import sqlite_connection
from ..whatsapp.store import ChatNotAllowed, MessageConflict, MessageNotFound
from .contracts import AgentSetting, EvidenceReference, LeadAgentJob, LeadRequest, LeadSnapshot

Job = TypeVar("Job", bound=LeadAgentJob)
Submission = TypeVar("Submission", bound=BaseModel)
Page = TypeVar("Page", bound=BaseModel)
Setting = TypeVar("Setting", bound=AgentSetting)

def campaign_chat(connection: Connection, campaign_id: str) -> str:
    row = connection.execute(
        """
        SELECT inbox.chat_id FROM campaign_plans AS plan
        JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
        WHERE plan.campaign_id = ?
        """,
        (campaign_id,),
    ).fetchone()
    if row is None:
        raise MessageNotFound("Campaign was not found")
    return row["chat_id"]


def canonical_snapshot(connection: Connection, chat_id: str, request: LeadRequest) -> LeadSnapshot | None:
    canonical = connection.execute(
        "SELECT chat_id, merged_into, snapshot_json FROM canonical_leads WHERE id = ?", (request.lead_id,),
    ).fetchone()
    placeholders = ", ".join("?" for _ in request.observation_sequences)
    links = connection.execute(
        f"SELECT lead_id FROM canonical_lead_observations WHERE observation_sequence IN ({placeholders})",
        request.observation_sequences,
    ).fetchall()
    if canonical is None:
        if links:
            raise MessageConflict("Use the canonical lead ID for linked observations")
        return None
    if (
        canonical["chat_id"] != chat_id or canonical["merged_into"] is not None
        or len(links) != len(request.observation_sequences)
        or any(link["lead_id"] != request.lead_id for link in links)
    ):
        raise MessageConflict("Evidence must belong to the active canonical lead and campaign chat")
    return LeadSnapshot.model_validate_json(canonical["snapshot_json"])


@dataclass(frozen=True)
class LeadAgentClaim:
    job_id: str
    token: str
    lead: LeadSnapshot
    campaign: CampaignPlan
    observations: dict[int, LeadObservation]
    context: dict | None = None


class LeadAgentStore(Generic[Job, Submission, Page, Setting]):
    agent: Literal["summary", "drafting"]
    result_field: Literal["summary", "draft"]
    job_model: type[Job]
    submission_model: type[Submission]
    page_model: type[Page]
    setting_model: type[Setting]
    result_model: type[BaseModel]
    def __init__(self, db_path: Path, allowed_chats: frozenset[str], *, lease_seconds: int = 120, max_attempts: int = 3) -> None:
        if lease_seconds < 1 or max_attempts < 1:
            raise ValueError("Lead agent lease duration and attempt limit must be positive")
        self.db_path = db_path
        self.allowed_chats = allowed_chats
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self._job_query = f"""
            SELECT task.*, plan.inbound_id, completion.sequence AS completion_sequence
            FROM {self.agent}_jobs AS task
            JOIN campaign_plans AS plan ON plan.campaign_id = task.campaign_id
            LEFT JOIN {self.agent}_completions AS completion ON completion.job_id = task.id
        """

    def _check_chat(self, chat_id: str) -> None:
        if chat_id not in self.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")

    def _setting(self, connection: Connection, chat_id: str) -> Setting:
        row = connection.execute(
            "SELECT * FROM chat_agent_settings WHERE chat_id = ? AND agent = ?", (chat_id, self.agent),
        ).fetchone()
        return self.setting_model.model_validate(dict(row)) if row else self.setting_model(
            chat_id=chat_id, enabled=True, updated_at=None,
        )

    def get_setting(self, chat_id: str, *, connection: Connection | None = None) -> Setting:
        self._check_chat(chat_id)
        if connection is not None:
            return self._setting(connection, chat_id)
        with sqlite_connection(self.db_path) as owned_connection:
            return self._setting(owned_connection, chat_id)

    def set_setting(self, chat_id: str, enabled: bool, *, connection: Connection | None = None) -> Setting:
        self._check_chat(chat_id)
        scope = nullcontext(connection) if connection is not None else sqlite_connection(self.db_path, write=True)
        with scope as connection:
            connection.execute(
                """
                INSERT INTO chat_agent_settings (chat_id, agent, enabled, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id, agent) DO UPDATE SET enabled = excluded.enabled, updated_at = excluded.updated_at
                WHERE chat_agent_settings.enabled <> excluded.enabled
                """,
                (chat_id, self.agent, enabled, time.time()),
            )
            return self._setting(connection, chat_id)

    def _add_completion(self, connection: Connection, job_id: str) -> None:
        connection.execute(f"INSERT INTO {self.agent}_completions (job_id) VALUES (?)", (job_id,))

    def _linked_observations(self, connection: Connection, job_id: str) -> list[Row]:
        return connection.execute(
            f"""
            SELECT evidence.sequence, evidence.source_url, evidence.observation_json
            FROM {self.agent}_job_observations AS link
            JOIN source_observations AS evidence ON evidence.sequence = link.observation_sequence
            WHERE link.job_id = ? ORDER BY evidence.sequence
            """,
            (job_id,),
        ).fetchall()

    @staticmethod
    def _check_evidence(connection: Connection, chat_id: str, sequences: list[int]) -> None:
        parameters = ", ".join("?" for _ in sequences)
        available = connection.execute(
            f"""
            SELECT COUNT(*) FROM source_observations AS evidence
            JOIN scraper_runs AS run ON run.id = evidence.run_id
            JOIN campaign_plans AS plan ON plan.campaign_id = run.campaign_id
            JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
            WHERE inbox.chat_id = ? AND evidence.sequence IN ({parameters})
            """,
            (chat_id, *sequences),
        ).fetchone()[0]
        if available != len(sequences):
            raise MessageNotFound("One or more source observations are unavailable for the campaign chat")

    def submit(
        self, request: LeadRequest, *, context_json: str | None = None,
        connection: Connection | None = None,
    ) -> Submission:
        if connection is not None:
            return self._submit(connection, request, context_json)
        with sqlite_connection(self.db_path, write=True) as owned_connection:
            return self._submit(owned_connection, request, context_json)

    def _submit(self, connection: Connection, request: LeadRequest, context_json: str | None) -> Submission:
        chat_id = campaign_chat(connection, request.campaign_id)
        self._check_chat(chat_id)
        canonical = canonical_snapshot(connection, chat_id, request)
        existing = connection.execute(
            self._job_query + " WHERE task.chat_id = ? AND task.lead_id = ?", (chat_id, request.lead_id),
        ).fetchone()
        if existing is not None:
            return self.submission_model(disposition="duplicate", job=self._view(connection, existing))

        if canonical is not None and request.lead != canonical:
            raise MessageConflict("Agent input must match the saved canonical lead")
        self._check_evidence(connection, chat_id, request.observation_sequences)
        enabled = self._setting(connection, chat_id).enabled
        job_id = uuid4().hex
        now = time.time()
        connection.execute(
            f"""
            INSERT INTO {self.agent}_jobs (
                id, chat_id, campaign_id, lead_id, lead_json, enabled,
                status, available_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (job_id, chat_id, request.campaign_id, request.lead_id, request.lead.model_dump_json(), enabled,
             "queued" if enabled else "skipped", now, now, now),
        )
        connection.executemany(
            f"INSERT INTO {self.agent}_job_observations (job_id, observation_sequence) VALUES (?, ?)",
            [(job_id, sequence) for sequence in request.observation_sequences],
        )
        if context_json is not None:
            connection.execute(
                f"UPDATE {self.agent}_jobs SET context_json = ? WHERE id = ?", (context_json, job_id),
            )
        if not enabled:
            self._add_completion(connection, job_id)
        return self.submission_model(
            disposition="accepted", job=self._view(connection, self._row(connection, job_id)),
        )

    def _row(self, connection: Connection, job_id: str) -> Row:
        row = connection.execute(self._job_query + " WHERE task.id = ?", (job_id,)).fetchone()
        if row is None:
            raise MessageNotFound(f"{self.agent.capitalize()} job was not found")
        self._check_chat(row["chat_id"])
        return row

    def _view(self, connection: Connection, row: Row) -> Job:
        payload = row[f"{self.result_field}_json"]
        fields = {self.result_field: self.result_model.model_validate_json(payload) if payload else None}
        if "context_json" in row.keys():
            fields["context"] = json.loads(row["context_json"])
        return self.job_model(
            **dict(row),
            lead=LeadSnapshot.model_validate_json(row["lead_json"]),
            evidence=[
                EvidenceReference(observation_sequence=item["sequence"], source_url=item["source_url"])
                for item in self._linked_observations(connection, row["id"])
            ],
            **fields,
        )

    def get(self, job_id: str, *, connection: Connection | None = None) -> Job:
        if connection is not None:
            return self._view(connection, self._row(connection, job_id))
        with sqlite_connection(self.db_path) as owned_connection:
            owned_connection.execute("BEGIN")
            return self._view(owned_connection, self._row(owned_connection, job_id))

    def results(self, after: int, limit: int, chat_id: str | None = None) -> Page:
        if chat_id is not None:
            self._check_chat(chat_id)
        chats = [chat_id] if chat_id is not None else sorted(self.allowed_chats)
        if not chats:
            return self.page_model(jobs=[], next_cursor=after)
        parameters = ", ".join("?" for _ in chats)
        with sqlite_connection(self.db_path) as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                self._job_query + f"""
                WHERE completion.sequence > ? AND task.chat_id IN ({parameters})
                ORDER BY completion.sequence LIMIT ?
                """,
                (after, *chats, limit),
            ).fetchall()
            jobs = [self._view(connection, row) for row in rows]
        return self.page_model(jobs=jobs, next_cursor=rows[-1]["completion_sequence"] if rows else after)

    def claim(self) -> LeadAgentClaim | None:
        if not self.allowed_chats:
            return None
        chats = sorted(self.allowed_chats)
        parameters = ", ".join("?" for _ in chats)
        with sqlite_connection(self.db_path, write=True) as connection:
            now = time.time()
            expired = connection.execute(
                f"""
                UPDATE {self.agent}_jobs
                SET status = CASE WHEN attempts >= ? THEN 'failed' ELSE 'queued' END,
                    available_at = ?, lease_until = NULL, claim_token = NULL,
                    error_code = ?, updated_at = ?
                WHERE status = 'processing' AND lease_until <= ? AND chat_id IN ({parameters})
                RETURNING id, status
                """,
                (self.max_attempts, now, f"{self.agent}_lease_expired", now, now, *chats),
            ).fetchall()
            for job in expired:
                if job["status"] == "failed":
                    self._add_completion(connection, job["id"])

            row = connection.execute(
                f"""
                SELECT task.*, plan.plan_json FROM {self.agent}_jobs AS task
                JOIN campaign_plans AS plan ON plan.campaign_id = task.campaign_id
                WHERE task.status = 'queued' AND task.available_at <= ? AND task.chat_id IN ({parameters})
                ORDER BY task.available_at, task.created_at, task.id LIMIT 1
                """,
                (now, *chats),
            ).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            connection.execute(
                f"""
                UPDATE {self.agent}_jobs SET status = 'processing', attempts = attempts + 1,
                    claim_token = ?, lease_until = ?, error_code = NULL, updated_at = ? WHERE id = ?
                """,
                (token, now + self.lease_seconds, now, row["id"]),
            )
            return LeadAgentClaim(
                job_id=row["id"], token=token, lead=LeadSnapshot.model_validate_json(row["lead_json"]),
                context=json.loads(row["context_json"]) if "context_json" in row.keys() else None,
                campaign=CampaignPlan.model_validate_json(row["plan_json"]),
                observations={
                    item["sequence"]: LeadObservation.model_validate_json(item["observation_json"])
                    for item in self._linked_observations(connection, row["id"])
                },
            )

    def resolve(
        self, claim: LeadAgentClaim, *, output: BaseModel | None = None, error_code: str | None = None,
    ) -> None:
        if (output is None) == (error_code is None):
            raise ValueError("Resolve a lead agent claim with either an output or an error")
        with sqlite_connection(self.db_path, write=True) as connection:
            now = time.time()
            row = self._row(connection, claim.job_id)
            if row["status"] != "processing" or row["claim_token"] != claim.token or row["lease_until"] <= now:
                raise MessageConflict("Lead agent claim is no longer current")

            should_retry = output is None and row["attempts"] < self.max_attempts
            status = "ready" if output is not None else "queued" if should_retry else "failed"
            delay = min(5 * 2 ** min(row["attempts"] - 1, 6), 300) if should_retry else 0
            connection.execute(
                f"""
                UPDATE {self.agent}_jobs SET status = ?, {self.result_field}_json = ?, available_at = ?, updated_at = ?,
                    claim_token = NULL, lease_until = NULL, error_code = ? WHERE id = ?
                """,
                (status, output.model_dump_json() if output is not None else None, now + delay, now, error_code, claim.job_id),
            )
            if not should_retry:
                self._add_completion(connection, claim.job_id)
