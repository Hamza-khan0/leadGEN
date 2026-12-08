import time
from sqlite3 import Connection, Row
from uuid import uuid4

from ..drafting.contracts import DraftingContext, DraftingJob, DraftingRequest
from ..drafting.store import DraftingStore
from ..lead_agents.contracts import LeadAgentJob, LeadSnapshot
from ..lead_agents.store import campaign_chat, canonical_snapshot
from ..storage import sqlite_connection
from ..summary.contracts import SummaryJob, SummaryRequest
from ..summary.store import SummaryStore
from ..whatsapp.contracts import OutboundMessage
from ..whatsapp.store import ChatNotAllowed, MessageConflict, MessageNotFound, WhatsAppStore
from .contracts import DeliveryFilter, PackageJob, PackagePage, PackageRequest, PackageSubmission
from .formatting import format_package

TERMINAL = frozenset({"ready", "skipped", "failed"})
DELIVERY_WHERE: dict[DeliveryFilter, str] = {
    "pending": "(package.status = 'waiting' OR outbox.status IN ('queued', 'processing'))",
    "delivered": "outbox.status = 'completed'",
    "attention": "(package.status = 'blocked' OR outbox.status IN ('uncertain', 'failed'))",
}
PACKAGE_QUERY = """
SELECT package.*, plan.inbound_id, summary.lead_json,
    summary.status AS summary_status, summary.enabled AS summary_enabled,
    drafting.status AS drafting_status, drafting.enabled AS drafting_enabled,
    outbox.status AS outbound_status, outbox.error_code AS outbound_error_code, outbox.provider_message_id
FROM packaging_jobs AS package
JOIN campaign_plans AS plan ON plan.campaign_id = package.campaign_id
JOIN summary_jobs AS summary ON summary.id = package.summary_job_id
JOIN drafting_jobs AS drafting ON drafting.id = package.drafting_job_id
LEFT JOIN whatsapp_messages AS outbox ON outbox.id = package.outbound_message_id
"""


class PackagingStore:
    def __init__(self, summary: SummaryStore, drafting: DraftingStore, whatsapp: WhatsAppStore) -> None:
        self.summary = summary
        self.drafting = drafting
        self.whatsapp = whatsapp
        self.db_path = whatsapp.db_path
        self.allowed_chats = whatsapp.allowed_chats

    def _check_chat(self, chat_id: str) -> None:
        if chat_id not in self.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")

    @staticmethod
    def _view(row: Row) -> PackageJob:
        return PackageJob(**dict(row), lead=LeadSnapshot.model_validate_json(row["lead_json"]))

    def _get(self, connection: Connection, job_id: str) -> PackageJob:
        row = connection.execute(PACKAGE_QUERY + " WHERE package.id = ?", (job_id,)).fetchone()
        if row is None:
            raise MessageNotFound("Packaging job was not found")
        self._check_chat(row["chat_id"])
        return self._view(row)

    def get(self, job_id: str, *, connection: Connection | None = None) -> PackageJob:
        if connection is not None:
            return self._get(connection, job_id)
        with sqlite_connection(self.db_path) as owned_connection:
            return self._get(owned_connection, job_id)

    def suppress_duplicate(self, connection: Connection, job_id: str) -> None:
        now = time.time()
        connection.execute(
            """
            UPDATE packaging_jobs SET status = 'blocked', payload = '', error_code = 'canonical_duplicate',
                updated_at = ? WHERE id = ? AND status = 'waiting'
            """, (now, job_id),
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO canonical_duplicate_outbox (message_id)
            SELECT outbound_message_id FROM packaging_jobs WHERE id = ? AND outbound_message_id IS NOT NULL
            """, (job_id,),
        )
        connection.execute(
            """
            UPDATE whatsapp_messages SET status = 'failed', error_code = 'canonical_duplicate',
                last_outcome = 'failed', updated_at = ?
            WHERE id = (SELECT outbound_message_id FROM packaging_jobs WHERE id = ?)
                AND direction = 'outbound' AND kind = 'lead' AND status = 'queued'
            """, (now, job_id),
        )

    def list_jobs(
        self, after: int, limit: int, chat_id: str | None = None, *, delivery: DeliveryFilter | None = None,
    ) -> PackagePage:
        if chat_id is not None:
            self._check_chat(chat_id)
        chats = [chat_id] if chat_id is not None else sorted(self.allowed_chats)
        if not chats:
            return PackagePage(jobs=[], next_cursor=after)
        placeholders = ", ".join("?" for _ in chats)
        state_filter = " AND " + DELIVERY_WHERE[delivery] if delivery is not None else ""
        with sqlite_connection(self.db_path) as connection:
            rows = connection.execute(
                PACKAGE_QUERY + f"""
                WHERE package.sequence > ? AND package.chat_id IN ({placeholders}){state_filter}
                ORDER BY package.sequence LIMIT ?
                """,
                (after, *chats, limit),
            ).fetchall()
        return PackagePage(
            jobs=[self._view(row) for row in rows],
            next_cursor=rows[-1]["sequence"] if rows else after,
        )

    @staticmethod
    def _check_snapshot(job: LeadAgentJob, request: PackageRequest) -> None:
        if (
            job.campaign_id != request.campaign_id
            or job.lead != request.lead
            or [ref.observation_sequence for ref in job.evidence] != request.observation_sequences
        ):
            raise MessageConflict("Existing agent job belongs to a different lead snapshot")

    def submit(self, request: PackageRequest, *, connection: Connection | None = None) -> PackageSubmission:
        if connection is not None:
            connection.execute("SAVEPOINT submit_package")
            try:
                return self._submit(connection, request)
            except BaseException:
                connection.execute("ROLLBACK TO submit_package")
                raise
            finally:
                connection.execute("RELEASE submit_package")
        with sqlite_connection(self.db_path, write=True) as owned_connection:
            return self._submit(owned_connection, request)

    def _submit(self, connection: Connection, request: PackageRequest) -> PackageSubmission:
        chat_id = campaign_chat(connection, request.campaign_id)
        self._check_chat(chat_id)
        canonical = canonical_snapshot(connection, chat_id, request)
        existing = connection.execute(
            PACKAGE_QUERY + " WHERE package.chat_id = ? AND package.lead_id = ?",
            (chat_id, request.lead_id),
        ).fetchone()
        if existing is not None:
            return PackageSubmission(disposition="duplicate", job=self._view(existing))

        if canonical is not None and request.lead != canonical:
            raise MessageConflict("Package details must match the saved canonical lead")
        common = request.model_dump(exclude={"drafting_context"})
        summary = self.summary.submit(SummaryRequest.model_validate(common), connection=connection).job
        self._check_snapshot(summary, request)
        draft_request = DraftingRequest(
            **common, context=request.drafting_context or DraftingContext(),
        )
        drafting = self.drafting.submit(draft_request, connection=connection).job
        self._check_snapshot(drafting, request)
        if request.drafting_context is not None and drafting.context != request.drafting_context:
            raise MessageConflict("Existing drafting job has different sender context")

        job_id = uuid4().hex
        now = time.time()
        connection.execute(
            """
            INSERT INTO packaging_jobs (id, chat_id, campaign_id, lead_id, summary_job_id, drafting_job_id,
                status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'waiting', ?, ?)
            """,
            (job_id, chat_id, request.campaign_id, request.lead_id, summary.id, drafting.id, now, now),
        )
        if summary.status in TERMINAL and drafting.status in TERMINAL:
            self._finish(connection, job_id, summary, drafting)
        return PackageSubmission(disposition="accepted", job=self._get(connection, job_id))

    def process_next(self) -> bool:
        if not self.allowed_chats:
            return False
        placeholders = ", ".join("?" for _ in self.allowed_chats)
        with sqlite_connection(self.db_path, write=True) as connection:
            row = connection.execute(
                PACKAGE_QUERY + f"""
                WHERE package.status = 'waiting' AND package.chat_id IN ({placeholders})
                  AND summary.status IN ('ready','skipped','failed') AND drafting.status IN ('ready','skipped','failed')
                ORDER BY package.sequence LIMIT 1
                """,
                tuple(sorted(self.allowed_chats)),
            ).fetchone()
            if row is None:
                return False
            summary = self.summary.get(row["summary_job_id"], connection=connection)
            drafting = self.drafting.get(row["drafting_job_id"], connection=connection)
            self._finish(connection, row["id"], summary, drafting)
            return True

    def _finish(self, connection: Connection, job_id: str, summary: SummaryJob, drafting: DraftingJob) -> None:
        payload = format_package(summary, drafting)
        try:
            submitted = self.whatsapp.enqueue(OutboundMessage(
                inbound_id=summary.inbound_id, idempotency_key=summary.lead_id, kind="lead", text=payload,
            ), connection=connection)
        except MessageConflict:
            connection.execute(
                """
                UPDATE packaging_jobs SET status = 'blocked', payload = ?, error_code = 'outbox_message_conflict',
                    updated_at = ? WHERE id = ?
                """,
                (payload, time.time(), job_id),
            )
            return
        if submitted.message is None:
            raise RuntimeError("The WhatsApp outbox returned no lead message ID")
        connection.execute(
            """
            UPDATE packaging_jobs SET status = 'packaged', payload = ?, outbound_message_id = ?,
                updated_at = ? WHERE id = ?
            """,
            (payload, submitted.message.id, time.time(), job_id),
        )
