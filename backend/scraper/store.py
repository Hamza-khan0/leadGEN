import json
from hashlib import sha256
from pathlib import Path
from urllib.parse import urldefrag

from ..coding.contracts import LeadObservation
from ..scheduler.contracts import RunClaim, RunCounts, RunResult
from ..scheduler.store import SchedulerStore
from ..storage import sqlite_connection
from ..whatsapp.store import ChatNotAllowed, MessageNotFound
from .contracts import ObservationPage, ObservationView, SourceView, ValidatedSource

POLICY_SKIPS = {
    "robots_disallowed", "access_restricted", "source_out_of_scope", "source_redirect_out_of_scope",
    "robots_redirect_out_of_scope", "robots_visit_window", "source_access_method", "lead_cap_reached",
}
RUN_SCOPE = """
JOIN scraper_runs AS run ON run.id = {table}.run_id
JOIN campaign_plans AS plan ON plan.campaign_id = run.campaign_id
JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
"""


def _observation_key(seed_url: str, observation: LeadObservation) -> str:
    if observation.source_record_id:
        identity = (urldefrag(seed_url).url, observation.source_record_id)
    else:
        identity = (
            urldefrag(observation.source_url).url, observation.name.casefold(),
            (observation.location or "").casefold(), observation.website,
            (observation.business_email or "").casefold(), observation.business_phone,
        )
    return sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


class ObservationStore:
    def __init__(self, db_path: Path, allowed_chats: frozenset[str]) -> None:
        self.db_path = db_path
        self.allowed_chats = allowed_chats

    def finish(self, scheduler: SchedulerStore, claim: RunClaim, sources: list[ValidatedSource]) -> None:
        run_id = claim.run.id
        with sqlite_connection(self.db_path, write=True) as connection:
            discovered = sum(source.discovered for source in sources)
            accepted = sum(len(source.observations) for source in sources)
            added = 0
            for source in sources:
                result = source.result
                connection.execute(
                    """
                    INSERT INTO scraper_source_results (
                        run_id, source_index, seed_url, status, pages, error_code, retryable
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id, source_index) DO UPDATE SET status = excluded.status,
                        pages = excluded.pages, error_code = excluded.error_code, retryable = excluded.retryable
                    """,
                    (run_id, result.source_index, source.seed_url, result.status, result.pages,
                     result.error_code, result.retryable),
                )
                for observation in source.observations:
                    added += connection.execute(
                        """
                        INSERT INTO source_observations (
                            run_id, source_index, observation_key, source_url, source_record_id,
                            observed_at, observation_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(run_id, observation_key) DO NOTHING
                        """,
                        (run_id, result.source_index, _observation_key(source.seed_url, observation),
                         observation.source_url, observation.source_record_id, observation.observed_at.timestamp(),
                         observation.model_dump_json()),
                    ).rowcount

            errors = [
                source.result for source in sources if source.result.error_code not in {None, "lead_cap_reached"}
            ]
            if not errors:
                outcome, code = "succeeded", None
            elif accepted or any(source.result.status == "ok" for source in sources):
                outcome, code = "partially_succeeded", "partial_source_results"
            elif all(source.error_code in POLICY_SKIPS for source in errors):
                outcome, code = "skipped", errors[0].error_code
            elif any(source.retryable for source in errors) and all(
                source.retryable or source.error_code in POLICY_SKIPS for source in errors
            ):
                outcome, code = "retry", next(source.error_code for source in errors if source.retryable)
            else:
                outcome, code = "failed", errors[0].error_code
            counts = RunCounts(discovered=discovered, added=added, matched=accepted - added)
            scheduler.report(run_id, RunResult(
                claim_token=claim.claim_token, outcome=outcome, error_code=code, counts=counts,
            ), connection=connection)

    def _check_run(self, connection, run_id: str) -> None:
        row = connection.execute(
            """
            SELECT inbox.chat_id FROM scraper_runs AS run
            JOIN campaign_plans AS plan ON plan.campaign_id = run.campaign_id
            JOIN whatsapp_messages AS inbox ON inbox.id = plan.inbound_id
            WHERE run.id = ?
            """,
            (run_id,),
        ).fetchone()
        if row is None:
            raise MessageNotFound("Scraper run was not found")
        if row["chat_id"] not in self.allowed_chats:
            raise ChatNotAllowed("Chat is outside the configured allowlist")

    def sources(self, run_id: str) -> list[SourceView]:
        with sqlite_connection(self.db_path) as connection:
            self._check_run(connection, run_id)
            rows = connection.execute(
                "SELECT * FROM scraper_source_results WHERE run_id = ? ORDER BY source_index",
                (run_id,),
            ).fetchall()
        return [SourceView.model_validate(dict(row)) for row in rows]

    def observations(self, after: int, limit: int, *, run_id: str | None = None) -> ObservationPage:
        if not self.allowed_chats:
            return ObservationPage(observations=[], next_cursor=after)
        placeholders = ", ".join("?" for _ in self.allowed_chats)
        clause = f" WHERE observation.sequence > ? AND inbox.chat_id IN ({placeholders})"
        args = (after, *sorted(self.allowed_chats))
        with sqlite_connection(self.db_path) as connection:
            if run_id is not None:
                self._check_run(connection, run_id)
                clause += " AND observation.run_id = ?"
                args += (run_id,)
            rows = connection.execute(
                """
                SELECT observation.*, run.campaign_id, source.seed_url
                FROM source_observations AS observation
                JOIN scraper_source_results AS source
                    ON source.run_id = observation.run_id AND source.source_index = observation.source_index
                """ + RUN_SCOPE.format(table="observation") + clause + " ORDER BY observation.sequence LIMIT ?",
                (*args, limit),
            ).fetchall()
        observations = [
            ObservationView(**dict(row), observation=LeadObservation.model_validate_json(row["observation_json"]))
            for row in rows
        ]
        return ObservationPage(
            observations=observations, next_cursor=observations[-1].sequence if observations else after,
        )
