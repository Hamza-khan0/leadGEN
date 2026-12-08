from datetime import datetime, timezone
from sqlite3 import Connection, Row
from time import time
from uuid import uuid4

from ..coding.contracts import LeadObservation
from ..lead_agents.contracts import LeadSnapshot
from ..packaging.contracts import PackageRequest
from ..packaging.store import PackagingStore
from ..storage import sqlite_connection
from ..whatsapp.store import ChatNotAllowed, MessageConflict, MessageNotFound
from .contracts import LeadDetail, LeadPage, LeadView
from .identity import combine, match_keys, snapshot

REVIEW_SIZE = 50
OBSERVATIONS = """
SELECT observation.*, run.campaign_id, source.seed_url
FROM source_observations AS observation
JOIN scraper_source_results AS source USING (run_id, source_index)
JOIN scraper_runs AS run ON run.id = observation.run_id
JOIN campaign_plans AS plan ON plan.campaign_id = run.campaign_id
JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
"""
LEADS = """
SELECT lead.*, forwarding.campaign_id, forwarding.package_id, forwarding.error_code,
    package.status AS package_status, outbox.status AS outbound_status
FROM canonical_leads AS lead JOIN lead_forwarding AS forwarding ON forwarding.lead_id = lead.id
LEFT JOIN packaging_jobs AS package ON package.id = forwarding.package_id
LEFT JOIN whatsapp_messages AS outbox ON outbox.id = package.outbound_message_id
"""


class LeadStore:
    def __init__(self, packaging: PackagingStore) -> None:
        self.packaging = packaging
        self.db_path = packaging.db_path
        self.allowed_chats = packaging.allowed_chats

    def _check_chat(self, chat_id: str) -> None:
        if chat_id not in self.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")

    def ingest(self) -> bool:
        progressed = False
        with sqlite_connection(self.db_path, write=True) as connection:
            for chat_id in sorted(self.allowed_chats):
                progressed |= self._ingest_chat(connection, chat_id)
        return progressed

    def _ingest_chat(self, connection: Connection, chat_id: str) -> bool:
        state = connection.execute(
            "SELECT last_sequence, entries_since_review FROM lead_ingest_state WHERE chat_id = ?", (chat_id,),
        ).fetchone()
        last_sequence, pending = tuple(state) if state is not None else (0, 0)
        rows = connection.execute(
            OBSERVATIONS + " WHERE inbox.chat_id = ? AND observation.sequence > ?"
            " ORDER BY observation.sequence LIMIT ?", (chat_id, last_sequence, REVIEW_SIZE - pending),
        ).fetchall()
        if not rows:
            return False
        for row in rows:
            self._link(connection, chat_id, row)
        pending += len(rows)
        if pending == REVIEW_SIZE:
            self._review(connection, chat_id)
            pending = 0
        connection.execute(
            """
            INSERT INTO lead_ingest_state (chat_id, last_sequence, entries_since_review) VALUES (?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET last_sequence = excluded.last_sequence,
                entries_since_review = excluded.entries_since_review
            """,
            (chat_id, rows[-1]["sequence"], pending),
        )
        return True

    @staticmethod
    def _matches(connection: Connection, chat_id: str, keys: set[str]) -> list[Row]:
        parameters = ", ".join("?" for _ in keys)
        return connection.execute(
            f"""
            SELECT DISTINCT lead.* FROM canonical_lead_keys AS key
            JOIN canonical_leads AS lead ON lead.id = key.lead_id
            WHERE key.chat_id = ? AND key.match_key IN ({parameters}) AND lead.merged_into IS NULL
            ORDER BY lead.sequence
            """,
            (chat_id, *sorted(keys)),
        ).fetchall()

    def _link(self, connection: Connection, chat_id: str, row: Row) -> None:
        observation = LeadObservation.model_validate_json(row["observation_json"])
        exact, review = match_keys(row["seed_url"], observation)
        lead = snapshot(observation)
        matches = self._matches(connection, chat_id, exact)
        if matches:
            keeper, *duplicates = matches
            lead_id = keeper["id"]
            for duplicate in duplicates:
                self._merge(connection, chat_id, lead_id, duplicate["id"])
            self._update_snapshot(connection, lead_id, lead, row["observed_at"], row["observed_at"])
        else:
            lead_id = uuid4().hex
            connection.execute(
                "INSERT INTO canonical_leads (id, chat_id, snapshot_json, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
                (lead_id, chat_id, lead.model_dump_json(), row["observed_at"], row["observed_at"]),
            )
            connection.execute(
                "INSERT INTO lead_forwarding (lead_id, chat_id, campaign_id, first_observation) VALUES (?, ?, ?, ?)",
                (lead_id, chat_id, row["campaign_id"], row["sequence"]),
            )
        connection.execute(
            "INSERT INTO canonical_lead_observations VALUES (?, ?, ?)", (row["sequence"], lead_id, chat_id),
        )
        connection.executemany(
            "INSERT OR IGNORE INTO canonical_lead_keys (chat_id, match_key, lead_id) VALUES (?, ?, ?)",
            [(chat_id, key, lead_id) for key in sorted(exact | review)],
        )
        connection.executemany(
            "INSERT OR IGNORE INTO lead_review_queue (chat_id, match_key) VALUES (?, ?)",
            [(chat_id, key) for key in sorted(review)],
        )

    @staticmethod
    def _update_snapshot(
        connection: Connection, lead_id: str, incoming: LeadSnapshot, first_seen: float, last_seen: float,
    ) -> None:
        row = connection.execute(
            "SELECT snapshot_json, last_seen FROM canonical_leads WHERE id = ?", (lead_id,),
        ).fetchone()
        saved = LeadSnapshot.model_validate_json(row["snapshot_json"])
        preferred, secondary = (incoming, saved) if last_seen > row["last_seen"] else (saved, incoming)
        connection.execute(
            "UPDATE canonical_leads SET snapshot_json = ?, first_seen = min(first_seen, ?),"
            " last_seen = max(last_seen, ?) WHERE id = ?",
            (combine(preferred, secondary).model_dump_json(), first_seen, last_seen, lead_id),
        )

    def _review(self, connection: Connection, chat_id: str) -> None:
        keys = connection.execute(
            "SELECT match_key FROM lead_review_queue WHERE chat_id = ? ORDER BY match_key", (chat_id,),
        ).fetchall()
        for row in keys:
            matches = self._matches(connection, chat_id, {row["match_key"]})
            if len(matches) > 1:
                keeper, *duplicates = matches
                for duplicate in duplicates:
                    self._merge(connection, chat_id, keeper["id"], duplicate["id"])
        connection.execute("DELETE FROM lead_review_queue WHERE chat_id = ?", (chat_id,))

    def _merge(self, connection: Connection, chat_id: str, keeper: str, duplicate: str) -> None:
        row = connection.execute("SELECT * FROM canonical_leads WHERE id = ?", (duplicate,)).fetchone()
        self._update_snapshot(
            connection, keeper, LeadSnapshot.model_validate_json(row["snapshot_json"]),
            row["first_seen"], row["last_seen"],
        )
        connection.execute(
            "UPDATE canonical_lead_observations SET lead_id = ? WHERE lead_id = ?", (keeper, duplicate),
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO canonical_lead_keys (chat_id, match_key, lead_id)
            SELECT chat_id, match_key, ? FROM canonical_lead_keys WHERE lead_id = ?
            """, (keeper, duplicate),
        )
        connection.execute("DELETE FROM canonical_lead_keys WHERE lead_id = ?", (duplicate,))
        connection.execute(
            "UPDATE canonical_leads SET merged_into = ? WHERE id = ? OR merged_into = ?", (keeper, duplicate, duplicate),
        )
        self._merge_forwarding(connection, chat_id, keeper, duplicate)

    def _merge_forwarding(self, connection: Connection, chat_id: str, keeper: str, duplicate: str) -> None:
        rows = connection.execute(
            """
            SELECT forwarding.*, package.status AS package_status, package.outbound_message_id
            FROM lead_forwarding AS forwarding
            LEFT JOIN packaging_jobs AS package ON package.id = forwarding.package_id
            LEFT JOIN whatsapp_messages AS outbox ON outbox.id = package.outbound_message_id
            WHERE forwarding.chat_id = ? AND forwarding.lead_id IN (?, ?)
            ORDER BY CASE outbox.status WHEN 'completed' THEN 0 WHEN 'uncertain' THEN 1 WHEN 'processing' THEN 1
                WHEN 'queued' THEN 2 ELSE CASE WHEN package.status = 'waiting' THEN 3
                WHEN forwarding.package_id IS NULL AND forwarding.error_code IS NULL THEN 4 ELSE 5 END END,
                forwarding.first_observation
            """, (chat_id, keeper, duplicate),
        ).fetchall()
        first, second = rows
        if second["package_id"] is not None:
            self.packaging.suppress_duplicate(connection, second["package_id"])
        connection.execute("DELETE FROM lead_forwarding WHERE lead_id = ?", (duplicate,))
        connection.execute(
            """
            UPDATE lead_forwarding SET campaign_id = ?, first_observation = ?, package_id = ?, error_code = ?
            WHERE lead_id = ?
            """, (first["campaign_id"], first["first_observation"], first["package_id"], first["error_code"], keeper),
        )

    def forward_next(self) -> bool:
        parameters = ", ".join("?" for _ in self.allowed_chats)
        with sqlite_connection(self.db_path, write=True) as connection:
            row = connection.execute(
                LEADS + f" WHERE forwarding.chat_id IN ({parameters}) AND forwarding.package_id IS NULL"
                " AND forwarding.error_code IS NULL AND lead.merged_into IS NULL"
                " ORDER BY forwarding.first_observation LIMIT 1", tuple(sorted(self.allowed_chats)),
            ).fetchone()
            if row is None:
                return False
            lead_id = row["id"]
            # Adopt a package already created through the API before this observation was canonicalized.
            previous = connection.execute(
                """
                SELECT package.id FROM canonical_lead_observations AS linked
                JOIN summary_job_observations AS evidence ON evidence.observation_sequence = linked.observation_sequence
                JOIN packaging_jobs AS package ON package.summary_job_id = evidence.job_id
                WHERE linked.lead_id = ? AND package.chat_id = ?
                    AND package.error_code IS NOT 'canonical_duplicate'
                    AND NOT EXISTS (
                        SELECT 1 FROM summary_job_observations AS other
                        LEFT JOIN canonical_lead_observations AS linked_other
                            ON linked_other.observation_sequence = other.observation_sequence
                        WHERE other.job_id = package.summary_job_id AND linked_other.lead_id IS NOT linked.lead_id
                    )
                    AND NOT EXISTS (SELECT 1 FROM lead_forwarding AS used WHERE used.package_id = package.id)
                ORDER BY package.sequence LIMIT 1
                """, (lead_id, row["chat_id"]),
            ).fetchone()
            if previous is not None:
                package_id = previous["id"]
            else:
                evidence = connection.execute(
                    "SELECT observation_sequence FROM canonical_lead_observations WHERE lead_id = ?"
                    " ORDER BY observation_sequence DESC LIMIT 12", (lead_id,),
                ).fetchall()
                request = PackageRequest(
                    campaign_id=row["campaign_id"], lead_id=lead_id,
                    lead=LeadSnapshot.model_validate_json(row["snapshot_json"]),
                    observation_sequences=[item["observation_sequence"] for item in evidence],
                )
                try:
                    package_id = self.packaging.submit(request, connection=connection).job.id
                except MessageConflict:
                    connection.execute(
                        "UPDATE lead_forwarding SET error_code = 'packaging_conflict' WHERE lead_id = ?", (lead_id,),
                    )
                    return True
            connection.execute("UPDATE lead_forwarding SET package_id = ? WHERE lead_id = ?", (package_id, lead_id))
            return True

    @staticmethod
    def _view(row: Row) -> LeadView:
        return LeadView(**dict(row), lead=LeadSnapshot.model_validate_json(row["snapshot_json"]))

    def list(
        self, after: int, limit: int, *, chat_id: str | None, campaign_id: str | None,
        search: str | None, source_url: str | None, seen_since: datetime | None,
    ) -> LeadPage:
        if chat_id is not None:
            self._check_chat(chat_id)
        chats = [chat_id] if chat_id is not None else sorted(self.allowed_chats)
        parameters = ", ".join("?" for _ in chats)
        clause = f" WHERE lead.merged_into IS NULL AND lead.sequence > ? AND lead.chat_id IN ({parameters})"
        args = [after, *chats]
        if campaign_id is not None:
            clause += """
                AND EXISTS (SELECT 1 FROM canonical_lead_observations AS link
                    JOIN source_observations AS observation ON observation.sequence = link.observation_sequence
                    JOIN scraper_runs AS run ON run.id = observation.run_id
                    WHERE link.lead_id = lead.id AND run.campaign_id = ?)
            """
            args.append(campaign_id)
        if source_url is not None:
            clause += """
                AND EXISTS (SELECT 1 FROM canonical_lead_observations AS link
                    JOIN source_observations AS observation ON observation.sequence = link.observation_sequence
                    WHERE link.lead_id = lead.id AND observation.source_url = ?)
            """
            args.append(source_url)
        if seen_since is not None:
            if seen_since.tzinfo is None:
                seen_since = seen_since.replace(tzinfo=timezone.utc)
            clause += " AND lead.last_seen >= ?"
            args.append(seen_since.timestamp())
        if search:
            clause += """ AND EXISTS (SELECT 1 FROM json_each(lead.snapshot_json)
                                                        WHERE instr(lower(value), lower(?)) > 0) """
            args.append(search)
        with sqlite_connection(self.db_path) as connection:
            rows = connection.execute(LEADS + clause + " ORDER BY lead.sequence LIMIT ?", (*args, limit)).fetchall()
        return LeadPage(leads=[self._view(row) for row in rows], next_cursor=rows[-1]["sequence"] if rows else after)

    def detail(self, lead_id: str, after: int, limit: int) -> LeadDetail:
        with sqlite_connection(self.db_path) as connection:
            connection.execute("BEGIN")
            row = connection.execute("SELECT chat_id, merged_into FROM canonical_leads WHERE id = ?", (lead_id,)).fetchone()
            if row is None:
                raise MessageNotFound("Lead was not found")
            self._check_chat(row["chat_id"])
            resolved = row["merged_into"] or lead_id
            current = connection.execute(LEADS + " WHERE lead.id = ?", (resolved,)).fetchone()
            observations = connection.execute(
                """
                SELECT observation.sequence, observation.source_url, observation.observed_at, run.campaign_id
                FROM canonical_lead_observations AS link
                JOIN source_observations AS observation ON observation.sequence = link.observation_sequence
                JOIN scraper_runs AS run ON run.id = observation.run_id
                WHERE link.lead_id = ? AND observation.sequence > ? ORDER BY observation.sequence LIMIT ?
                """, (resolved, after, limit),
            ).fetchall()
            package = self.packaging.get(current["package_id"], connection=connection) if current["package_id"] else None
        return LeadDetail(
            **self._view(current).model_dump(), requested_id=lead_id, package=package,
            observations=[dict(observation) for observation in observations],
            next_observation_cursor=observations[-1]["sequence"] if observations else after,
        )
