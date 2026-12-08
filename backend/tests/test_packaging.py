import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from backend.drafting.contracts import DraftProposal
from backend.packaging.contracts import PackageRequest
from backend.storage import sqlite_connection
from backend.tests import test_drafting
from backend.whatsapp.contracts import OutboundMessage, OutboundResult
from backend.whatsapp.store import MessageConflict


class PackagingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_drafting.DraftingTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.settings = self.fixture.fixture.settings
        self.client = self.fixture.client
        self.summary_worker = self.fixture.fixture.service
        self.drafting_worker = self.fixture.service
        self.store = self.settings.make_packaging_store()
        self.whatsapp = self.settings.make_store()
        initial = self.whatsapp.claim("outbound")
        self.assertEqual(initial.message.kind, "confirmation")
        self.whatsapp.report_outbound(initial.message.id, OutboundResult(
            claim_token=initial.claim_token, outcome="sent", provider_message_id="confirmed-fixture",
        ))

    def submit(self, lead_id="lead-1", **extra):
        return self.client.post("/api/packaging/jobs", json=self.fixture.payload(lead_id, **extra))

    def toggle(self, agent, enabled):
        response = self.client.patch(f"/api/{agent}/settings/chat-1", json={"enabled": enabled})
        self.assertEqual(response.status_code, 200, response.text)

    def test_all_four_settings_make_one_message_for_the_original_chat(self):
        for summary_on, drafting_on in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(summary_on=summary_on, drafting_on=drafting_on):
                self.toggle("summary", summary_on)
                self.toggle("drafting", drafting_on)
                lead_id = f"lead-{summary_on}-{drafting_on}"
                accepted = self.submit(lead_id)
                self.assertEqual(accepted.status_code, 202, accepted.text)
                job = accepted.json()["job"]
                self.assertEqual(job["summary_enabled"], summary_on)
                self.assertEqual(job["drafting_enabled"], drafting_on)
                self.assertEqual(job["status"], "waiting" if summary_on or drafting_on else "packaged")

                self.assertEqual(self.summary_worker.process_next(), summary_on)
                self.assertEqual(self.drafting_worker.process_next(), drafting_on)
                self.assertEqual(self.store.process_next(), summary_on or drafting_on)
                self.assertFalse(self.store.process_next())
                row = self.client.get(f"/api/packaging/jobs/{job['id']}").json()
                self.assertEqual(row["status"], "packaged")
                self.assertEqual(row["outbound_status"], "queued")
                self.assertEqual(row["chat_id"], "chat-1")
                self.assertIn("Market Road Bookshop", row["payload"])
                self.assertIn("public@example.com", row["payload"])
                self.assertEqual(row["payload"].count("https://example.com"), 1)
                self.assertEqual("\nSummary\n" in row["payload"], summary_on)
                self.assertEqual("\nDraft for review\n" in row["payload"], drafting_on)
                self.assertNotIn("unavailable", row["payload"])

                duplicate = self.submit(lead_id)
                self.assertEqual(duplicate.status_code, 200, duplicate.text)
                self.assertEqual(duplicate.json()["job"]["outbound_message_id"], row["outbound_message_id"])
                outbound = self.whatsapp.claim("outbound")
                self.assertEqual(outbound.message.kind, "lead")
                self.assertEqual(outbound.message.id, row["outbound_message_id"])
                self.assertEqual(outbound.message.inbound_id, self.fixture.fixture.campaign)
                self.assertEqual(outbound.message.chat_id, "chat-1")
                self.assertEqual(outbound.text, row["payload"])
                self.whatsapp.report_outbound(outbound.message.id, OutboundResult(
                    claim_token=outbound.claim_token, outcome="sent", provider_message_id=f"sent-{lead_id}",
                ))
                delivered = self.client.get(f"/api/packaging/jobs/{job['id']}").json()
                self.assertEqual(delivered["outbound_status"], "completed")
                self.assertEqual(delivered["provider_message_id"], f"sent-{lead_id}")
                self.assertIsNone(self.whatsapp.claim("outbound"))

        index = self.client.get("/api/packaging/jobs", params={"chat_id": "chat-1", "limit": 4}).json()
        self.assertEqual(len(index["jobs"]), 4)
        self.assertEqual(len({job["outbound_message_id"] for job in index["jobs"]}), 4)
        next_page = self.client.get("/api/packaging/jobs", params={"after": index["next_cursor"]}).json()
        self.assertEqual(next_page["jobs"], [])

    def test_waits_then_packages_the_available_summary_when_drafting_fails(self):
        self.drafting_worker.store.max_attempts = 1
        draft_advisor = self.fixture.advisor
        draft_advisor.draft.return_value = DraftProposal(message="Hello, could we talk?", evidence_sequences=[9999])
        job = self.submit().json()["job"]
        self.assertTrue(self.summary_worker.process_next())
        self.assertFalse(self.store.process_next())
        self.assertIsNone(self.whatsapp.claim("outbound"))

        self.assertTrue(self.drafting_worker.process_next())
        self.assertTrue(self.store.process_next())
        row = self.store.get(job["id"])
        self.assertIn("\nSummary\n", row.payload)
        self.assertIn("\nDraft unavailable", row.payload)
        self.assertEqual(row.drafting_status, "failed")

    def test_attaches_existing_matching_jobs_and_keeps_their_drafting_context(self):
        details = self.fixture.payload(context={"sender_name": "Sara", "tone": "friendly"})
        summary = self.client.post("/api/summary/jobs", json={k: v for k, v in details.items() if k != "context"}).json()["job"]
        drafting = self.client.post("/api/drafting/jobs", json=details).json()["job"]
        self.assertTrue(self.summary_worker.process_next())
        self.assertTrue(self.drafting_worker.process_next())

        accepted = self.submit()
        self.assertEqual(accepted.status_code, 202, accepted.text)
        job = accepted.json()["job"]
        self.assertEqual(job["summary_job_id"], summary["id"])
        self.assertEqual(job["drafting_job_id"], drafting["id"])
        self.assertEqual(job["status"], "packaged")
        self.assertEqual(self.client.get(f"/api/drafting/jobs/{drafting['id']}").json()["context"]["sender_name"], "Sara")

    def test_incompatible_agent_snapshot_rolls_back_other_agent_submission(self):
        prior = self.fixture.payload()
        prior["lead"] = {"name": "A different bookshop"}
        self.assertEqual(self.client.post("/api/drafting/jobs", json=prior).status_code, 202)
        conflict = self.submit()
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(self.client.get("/api/packaging/jobs").json()["jobs"], [])
        with sqlite_connection(self.settings.db_path, write=True) as connection:
            with self.assertRaises(MessageConflict):
                self.store.submit(PackageRequest.model_validate(self.fixture.payload()), connection=connection)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM summary_jobs").fetchone()[0], 0)
        self.assertFalse(self.summary_worker.process_next())
        self.assertIsNone(self.whatsapp.claim("outbound"))

    def test_outbox_error_rolls_back_and_concurrent_retries_publish_once(self):
        job = self.submit().json()["job"]
        self.assertTrue(self.summary_worker.process_next())
        self.assertTrue(self.drafting_worker.process_next())
        with patch.object(self.store.whatsapp, "enqueue", side_effect=RuntimeError("fixture queue error")):
            with self.assertRaisesRegex(RuntimeError, "fixture queue error"):
                self.store.process_next()
        self.assertEqual(self.store.get(job["id"]).status, "waiting")
        self.assertIsNone(self.whatsapp.claim("outbound"))

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: self.store.process_next(), range(2)))
        self.assertEqual(sorted(outcomes), [False, True])
        self.assertEqual(self.store.get(job["id"]).status, "packaged")
        self.assertIsNotNone(self.whatsapp.claim("outbound"))
        self.assertIsNone(self.whatsapp.claim("outbound"))

    def test_conflicting_existing_outbox_message_is_kept_and_job_is_blocked(self):
        self.toggle("summary", False)
        self.toggle("drafting", False)
        previous = self.whatsapp.enqueue(OutboundMessage(
            inbound_id=self.fixture.fixture.campaign, idempotency_key="lead-1", kind="lead", text="Existing message",
        )).message
        accepted = self.submit()
        self.assertEqual(accepted.status_code, 202, accepted.text)
        job = accepted.json()["job"]
        self.assertEqual(job["status"], "blocked")
        self.assertEqual(job["error_code"], "outbox_message_conflict")
        self.assertFalse(self.store.process_next())
        self.assertEqual(self.whatsapp.claim("outbound").message.id, previous.id)
        self.assertIsNone(self.whatsapp.claim("outbound"))


if __name__ == "__main__":
    unittest.main()
