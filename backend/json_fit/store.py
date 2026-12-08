from pathlib import Path
from sqlite3 import Connection, Row

from ..storage import sqlite_connection
from ..whatsapp.contracts import Claim
from ..whatsapp.store import ChatNotAllowed
from .contracts import LeadRequest, ParseDecision, ParseResult, PlannerBatch

MAX_CLARIFICATION_MESSAGES = 8
RESULT_QUERY = """
SELECT result.*, inbox.chat_id, inbox.created_at AS received_at
FROM json_fit_results AS result
JOIN whatsapp_messages AS inbox ON inbox.id = result.inbound_id
"""
INVALID_REFERENCE = (
    "I couldn't use that clarification reference. Reply with the latest reference and your "
    "answer, or send the complete lead request again."
)


class JsonFitStore:
    def __init__(self, db_path: Path, allowed_chats: frozenset[str]) -> None:
        self.db_path = db_path
        self.allowed_chats = allowed_chats

    def initialize(self, *migrations: Path) -> None:
        with sqlite_connection(self.db_path) as connection:
            for migration in migrations:
                connection.executescript(migration.read_text(encoding="utf-8"))

    @staticmethod
    def _to_result(row: Row) -> ParseResult:
        data = dict(row)
        request_json = data.pop("request_json")
        return ParseResult(
            **data, request=LeadRequest.model_validate_json(request_json) if request_json else None
        )

    def _get(self, connection: Connection, inbound_id: str) -> ParseResult | None:
        row = connection.execute(
            RESULT_QUERY + " WHERE result.inbound_id = ?", (inbound_id,)
        ).fetchone()
        if row is None:
            return None
        if row["chat_id"] not in self.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")
        return self._to_result(row)

    def get(self, inbound_id: str) -> ParseResult | None:
        with sqlite_connection(self.db_path) as connection:
            return self._get(connection, inbound_id)

    def ready_batch(self, after: int, limit: int) -> PlannerBatch:
        if not self.allowed_chats:
            return PlannerBatch(requests=[], next_cursor=after)
        chat_parameters = ", ".join("?" for _ in self.allowed_chats)
        with sqlite_connection(self.db_path) as connection:
            rows = connection.execute(
                RESULT_QUERY + f"""
                WHERE result.status = 'ready' AND result.sequence > ?
                    AND inbox.chat_id IN ({chat_parameters})
                ORDER BY result.sequence LIMIT ?
                """,
                (after, *sorted(self.allowed_chats), limit),
            ).fetchall()
        requests = [self._to_result(row) for row in rows]
        return PlannerBatch(requests=requests, next_cursor=requests[-1].sequence if requests else after)

    @staticmethod
    def open_clarification(connection: Connection, inbound_id: str, question: str) -> None:
        connection.execute(
            "INSERT INTO json_fit_questions (inbound_id, question) VALUES (?, ?)",
            (inbound_id, question),
        )

    @staticmethod
    def _open_parent(connection: Connection, chat_id: str, reference: str) -> Row | None:
        return connection.execute(
            """
            SELECT result.*, inbox.chat_id, COALESCE(result.user_message, external.question) AS open_question
            FROM json_fit_results AS result
            JOIN whatsapp_messages AS inbox ON inbox.id = result.inbound_id
            LEFT JOIN json_fit_questions AS external ON external.inbound_id = result.inbound_id
            WHERE result.inbound_id = ? AND inbox.chat_id = ?
              AND (result.status = 'needs_clarification' OR (result.status = 'ready' AND external.question IS NOT NULL))
              AND NOT EXISTS (
                  SELECT 1 FROM json_fit_results AS reply WHERE reply.parent_inbound_id = result.inbound_id
              )
            """,
            (reference, chat_id),
        ).fetchone()

    def clarification_history(self, chat_id: str, reference: str) -> tuple[list[str], str] | None:
        if chat_id not in self.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")
        with sqlite_connection(self.db_path) as connection:
            connection.execute("BEGIN")
            parent = self._open_parent(connection, chat_id, reference)
            if parent is None:
                return None
            rows = connection.execute(
                """
                WITH RECURSIVE history(inbound_id, parent_inbound_id, depth) AS (
                    SELECT inbound_id, parent_inbound_id, 0 FROM json_fit_results WHERE inbound_id = ?
                    UNION ALL
                    SELECT result.inbound_id, result.parent_inbound_id, history.depth + 1
                    FROM json_fit_results AS result
                    JOIN history ON result.inbound_id = history.parent_inbound_id
                    WHERE history.depth < ?
                )
                SELECT inbox.text FROM history
                JOIN whatsapp_messages AS inbox ON inbox.id = history.inbound_id
                ORDER BY history.depth DESC
                """,
                (reference, MAX_CLARIFICATION_MESSAGES - 1),
            ).fetchall()
            return [row["text"] for row in rows], parent["open_question"]

    def save(
        self, connection: Connection, claim: Claim, decision: ParseDecision, reference: str | None,
    ) -> ParseResult:
        inbound_id = claim.message.id
        existing = self._get(connection, inbound_id)
        if existing is not None:
            return existing

        root_inbound_id = inbound_id
        if reference is not None:
            parent = self._open_parent(connection, claim.message.chat_id, reference)
            if parent is None:
                decision = ParseDecision(status="invalid_reference", user_message=INVALID_REFERENCE)
                reference = None
            else:
                root_inbound_id = parent["root_inbound_id"]

        result = connection.execute(
            """
            INSERT INTO json_fit_results (
                inbound_id, parent_inbound_id, root_inbound_id, status, request_json, user_message
            ) VALUES (?, ?, ?, ?, ?, ?) RETURNING sequence
            """,
            (inbound_id, reference, root_inbound_id, decision.status,
             decision.request.model_dump_json() if decision.request else None, decision.user_message),
        ).fetchone()
        return ParseResult(
            **decision.model_dump(),
            sequence=result["sequence"],
            inbound_id=inbound_id,
            parent_inbound_id=reference,
            root_inbound_id=root_inbound_id,
            chat_id=claim.message.chat_id,
            received_at=claim.message.created_at,
        )
