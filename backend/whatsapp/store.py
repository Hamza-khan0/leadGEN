import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from ..storage import sqlite_connection
from .contracts import (
    Claim,
    Direction,
    InboundEvent,
    InboundResult,
    MessageStatus,
    OutboundMessage,
    OutboundResult,
    Reconciliation,
    Submission,
)


class MessageNotFound(Exception):
    pass


class MessageConflict(Exception):
    pass


class ChatNotAllowed(Exception):
    pass


class WhatsAppStore:
    def __init__(
        self,
        db_path: Path,
        allowed_chats: frozenset[str],
        *,
        lease_seconds: int = 120,
        max_attempts: int = 5,
    ) -> None:
        if lease_seconds < 1 or max_attempts < 1:
            raise ValueError("Lease duration and attempt limit must be positive")
        self.db_path = db_path
        self.allowed_chats = allowed_chats
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts

    def initialize(self, migration: Path) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite_connection(self.db_path) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(migration.read_text(encoding="utf-8"))

    def _check_chat(self, chat_id: str) -> None:
        if chat_id not in self.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")

    def _get(
        self, connection: sqlite3.Connection, direction: Direction, message_id: str
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM whatsapp_messages WHERE id = ? AND direction = ?",
            (message_id, direction),
        ).fetchone()
        if row is None:
            raise MessageNotFound("Message was not found")
        self._check_chat(row["chat_id"])
        return row

    def get(self, direction: Direction, message_id: str) -> MessageStatus:
        with sqlite_connection(self.db_path) as connection:
            return MessageStatus.model_validate(dict(self._get(connection, direction, message_id)))

    def receive(self, event: InboundEvent) -> Submission:
        self._check_chat(event.chat_id)
        if event.origin != "user":
            return Submission(disposition="ignored")

        with sqlite_connection(self.db_path, write=True) as connection:
            sent_by_leadgen = connection.execute(
                """
                SELECT 1 FROM whatsapp_messages
                WHERE direction = 'outbound' AND chat_id = ? AND provider_message_id = ?
                """,
                (event.chat_id, event.provider_message_id),
            ).fetchone()
            if sent_by_leadgen:
                return Submission(disposition="ignored")
            return self._submit(
                connection, "inbound", event.chat_id, event.provider_message_id, event.text,
                provider_message_id=event.provider_message_id,
            )

    def enqueue(
        self, message: OutboundMessage, *, connection: sqlite3.Connection | None = None,
    ) -> Submission:
        if connection is not None:
            return self._enqueue(connection, message)
        with sqlite_connection(self.db_path, write=True) as connection:
            return self._enqueue(connection, message)

    def _enqueue(self, connection: sqlite3.Connection, message: OutboundMessage) -> Submission:
        inbound = self._get(connection, "inbound", message.inbound_id)
        return self._submit(
            connection, "outbound", inbound["chat_id"],
            f"{message.kind}:{message.idempotency_key}", message.text,
            kind=message.kind, inbound_id=message.inbound_id,
        )

    def _submit(
        self,
        connection: sqlite3.Connection,
        direction: Direction,
        chat_id: str,
        key: str,
        text: str,
        *,
        kind: str | None = None,
        inbound_id: str | None = None,
        provider_message_id: str | None = None,
    ) -> Submission:
        existing = connection.execute(
            """
            SELECT * FROM whatsapp_messages
            WHERE direction = ? AND chat_id = ? AND message_key = ?
            """,
            (direction, chat_id, key),
        ).fetchone()
        if existing is not None:
            if existing["text"] != text or existing["inbound_id"] != inbound_id:
                raise MessageConflict("The message key is already in use with different content")
            return Submission(
                disposition="duplicate", message=MessageStatus.model_validate(dict(existing))
            )

        now = time.time()
        message_id = uuid4().hex
        connection.execute(
            """
            INSERT INTO whatsapp_messages (
                id, direction, chat_id, message_key, text, kind, inbound_id, provider_message_id,
                created_at, updated_at, available_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (message_id, direction, chat_id, key, text, kind, inbound_id, provider_message_id,
             now, now, now),
        )
        row = self._get(connection, direction, message_id)
        return Submission(disposition="accepted", message=MessageStatus.model_validate(dict(row)))

    def _expire_leases(self, connection: sqlite3.Connection, direction: Direction, now: float) -> None:
        if not self.allowed_chats:
            return
        chats = tuple(sorted(self.allowed_chats))
        scope = f" AND chat_id IN ({', '.join('?' for _ in chats)})"
        if direction == "outbound":
            connection.execute(
                """
                UPDATE whatsapp_messages
                SET status = 'uncertain', error_code = 'send_lease_expired',
                    lease_until = NULL, updated_at = ?
                WHERE direction = 'outbound' AND status = 'processing' AND lease_until <= ?
                """ + scope,
                (now, now, *chats),
            )
        else:
            connection.execute(
                """
                UPDATE whatsapp_messages
                SET status = CASE WHEN attempts >= ? THEN 'failed' ELSE 'queued' END,
                    error_code = 'processing_lease_expired', claim_token = NULL,
                    lease_until = NULL, available_at = ?, updated_at = ?
                WHERE direction = 'inbound' AND status = 'processing' AND lease_until <= ?
                """ + scope,
                (self.max_attempts, now, now, now, *chats),
            )

    def claim(self, direction: Direction, *, message_id: str | None = None) -> Claim | None:
        if not self.allowed_chats:
            return None

        with sqlite_connection(self.db_path, write=True) as connection:
            if message_id is not None:
                self._get(connection, direction, message_id)
            now = time.time()
            self._expire_leases(connection, direction, now)
            chat_parameters = ", ".join("?" for _ in self.allowed_chats)
            id_filter = " AND id = ?" if message_id is not None else ""
            arguments = (direction, now, *sorted(self.allowed_chats))
            if message_id is not None:
                arguments += (message_id,)
            row = connection.execute(
                f"""
                SELECT * FROM whatsapp_messages
                WHERE direction = ? AND status = 'queued' AND available_at <= ?
                    AND chat_id IN ({chat_parameters}){id_filter}
                ORDER BY available_at, created_at, id LIMIT 1
                """,
                arguments,
            ).fetchone()
            if row is None:
                return None

            token = uuid4().hex
            lease_until = now + self.lease_seconds
            connection.execute(
                """
                UPDATE whatsapp_messages
                SET status = 'processing', claim_token = ?, lease_until = ?,
                    attempts = attempts + 1, last_outcome = NULL, error_code = NULL, updated_at = ?
                WHERE id = ?
                """,
                (token, lease_until, now, row["id"]),
            )
            claimed = self._get(connection, direction, row["id"])
            return Claim(
                message=MessageStatus.model_validate(dict(claimed)),
                text=claimed["text"],
                claim_token=token,
                lease_expires_at=lease_until,
            )

    def reserve_receipt_check(self) -> MessageStatus | None:
        if not self.allowed_chats:
            return None
        now = time.time()
        parameters = ", ".join("?" for _ in self.allowed_chats)
        with sqlite_connection(self.db_path, write=True) as connection:
            self._expire_leases(connection, "outbound", now)
            row = connection.execute(
                f"""
                SELECT * FROM whatsapp_messages WHERE direction = 'outbound' AND status = 'uncertain'
                    AND available_at <= ? AND chat_id IN ({parameters})
                ORDER BY available_at, created_at, id LIMIT 1
                """, (now, *sorted(self.allowed_chats)),
            ).fetchone()
            if row is None:
                return None
            connection.execute("UPDATE whatsapp_messages SET available_at = ? WHERE id = ?", (now + 30, row["id"]))
            return MessageStatus.model_validate(dict(row))

    def report_inbound(self, message_id: str, result: InboundResult) -> MessageStatus:
        with sqlite_connection(self.db_path, write=True) as connection:
            return self._report(connection, "inbound", message_id, result)

    def report_outbound(self, message_id: str, result: OutboundResult) -> MessageStatus:
        with sqlite_connection(self.db_path, write=True) as connection:
            return self._report(connection, "outbound", message_id, result)

    def complete_inbound(
        self,
        claim: Claim,
        persist: Callable[[sqlite3.Connection], OutboundMessage | None],
    ) -> None:
        """Commit the handoff, its optional reply, and the inbox acknowledgment together."""
        with sqlite_connection(self.db_path, write=True) as connection:
            self._report(
                connection, "inbound", claim.message.id,
                InboundResult(claim_token=claim.claim_token, outcome="processed"),
            )
            reply = persist(connection)
            if reply is not None:
                self._enqueue(connection, reply)

    def _report(
        self,
        connection: sqlite3.Connection,
        direction: Direction,
        message_id: str,
        result: InboundResult | OutboundResult,
    ) -> MessageStatus:
        row = self._get(connection, direction, message_id)
        if row["claim_token"] != result.claim_token:
            raise MessageConflict("Claim is no longer current")

        outcome = result.outcome
        receipt = result.provider_message_id if isinstance(result, OutboundResult) else None
        if row["last_outcome"] == outcome:
            if direction == "outbound" and receipt != row["provider_message_id"]:
                raise MessageConflict("This claim already has a different provider message ID")
            return MessageStatus.model_validate(dict(row))
        if row["status"] != "processing":
            raise MessageConflict("Claim no longer accepts result reports")

        now = time.time()
        if row["lease_until"] <= now:
            raise MessageConflict("Claim has expired")
        return self._record_outcome(connection, direction, row, outcome, receipt, result.error_code, now)

    def reconcile(self, message_id: str, result: Reconciliation) -> MessageStatus:
        with sqlite_connection(self.db_path, write=True) as connection:
            now = time.time()
            self._expire_leases(connection, "outbound", now)
            row = self._get(connection, "outbound", message_id)
            if row["status"] != "uncertain":
                raise MessageConflict("Only uncertain outbound messages can be reconciled")
            return self._record_outcome(
                connection, "outbound", row, result.outcome,
                result.provider_message_id, result.error_code, now, clear_claim=True,
            )

    def _record_outcome(
        self,
        connection: sqlite3.Connection,
        direction: Direction,
        row: sqlite3.Row,
        outcome: str,
        receipt: str | None,
        error_code: str | None,
        now: float,
        *,
        clear_claim: bool = False,
    ) -> MessageStatus:
        available_at = now
        duplicate_block = direction == "outbound" and outcome in {"retry", "not_sent"} and connection.execute(
            "SELECT 1 FROM canonical_duplicate_outbox WHERE message_id = ?", (row["id"],),
        ).fetchone()
        if duplicate_block:
            status, error_code = "failed", "canonical_duplicate"
        elif outcome in {"sent", "processed"}:
            status = "completed"
        elif outcome == "uncertain":
            status = "uncertain"
        elif outcome in {"retry", "not_sent"} and row["attempts"] < self.max_attempts:
            status = "queued"
            available_at += min(5 * 2 ** min(row["attempts"] - 1, 6), 300)
        else:
            status = "failed"

        connection.execute(
            """
            UPDATE whatsapp_messages
            SET status = ?, last_outcome = ?, error_code = ?,
                provider_message_id = COALESCE(?, provider_message_id),
                lease_until = NULL, claim_token = ?, available_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, outcome, error_code, receipt, None if clear_claim else row["claim_token"],
             available_at, now, row["id"]),
        )
        updated = self._get(connection, direction, row["id"])
        return MessageStatus.model_validate(dict(updated))
