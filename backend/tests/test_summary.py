import time
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.coding.contracts import LeadObservation
from backend.main import WhatsAppSettings, create_app
from backend.scraper.contracts import SourceResult, ValidatedSource
from backend.scraper.store import ObservationStore
from backend.summary.agent import SummaryAgent
from backend.summary.contracts import SummaryDraft
from backend.summary.service import SummaryService
from backend.summary.store import SummaryStore
from backend.tests import test_scheduler
from backend.whatsapp.store import MessageConflict


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_scheduler.SchedulerTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.settings = self.fixture.settings
        self.client = self.fixture.client
        self.campaign = self.fixture.create_plan()
        self.fixture.service.reconcile()
        self.fixture.ready_scraper(self.campaign)
        self.fixture.set_clock(9)
        self.fixture.service.reconcile()
        run = self.fixture.store.claim()
        source_url = "https://example.com"
        raw = ObservationStore(self.settings.db_path, self.settings.allowed_chats)
        raw.finish(self.fixture.store, run, [ValidatedSource(
            result=SourceResult(source_index=0, status="ok", pages=1),
            seed_url=source_url, discovered=1, observations=[
                LeadObservation(
                    name="Market Road Bookshop", location="Lahore", observed_at=self.fixture.base,
                    source_url=source_url, business_email="public@example.com",
                    evidence=["Independent bookstore with a public contact page."],
                ),
            ],
        )])
        self.evidence_sequence = raw.observations(0, 10).observations[0].sequence
        self.store = self.settings.make_summary_store()
        self.advisor = Mock()
        self.advisor.summarize.return_value = self.draft(self.evidence_sequence)
        self.service = SummaryService(self.store, SummaryAgent(self.advisor))

    @staticmethod
    def draft(sequence):
        return SummaryDraft(
            summary="Market Road Bookshop is listed in Lahore.",
            match_status="supported", match_reason="The listing describes a bookstore and has public contact details.",
            evidence_sequences=[sequence],
        )

    def submit(self, lead_id="lead-1", evidence=None):
        return self.client.post("/api/summary/jobs", json={
            "campaign_id": self.campaign, "lead_id": lead_id,
            "lead": {"name": "Market Road Bookshop", "business_email": "public@example.com"},
            "observation_sequences": [self.evidence_sequence] if evidence is None else evidence,
        })

    def test_grounded_result_and_origin_are_published_once(self):
        submitted = self.submit()
        self.assertEqual(submitted.status_code, 202, submitted.text)
        job_id = submitted.json()["job"]["id"]
        self.assertEqual(self.submit().status_code, 200)
        self.assertTrue(self.service.process_next())
        self.assertFalse(self.service.process_next())

        call = self.advisor.summarize.call_args.args[0]
        self.assertNotIn("public@example.com", str(call))
        self.assertTrue(call["observations"][0]["public_contact_detected"]["email"])
        row = self.client.get(f"/api/summary/jobs/{job_id}").json()
        self.assertEqual(row["status"], "ready")
        self.assertEqual(row["inbound_id"], self.campaign)
        self.assertEqual(row["chat_id"], "chat-1")
        self.assertEqual(row["summary"]["citations"], [{
            "observation_sequence": self.evidence_sequence, "source_url": "https://example.com",
        }])
        self.assertEqual(self.client.get("/api/summary/results").json()["jobs"], [row])
        empty = self.client.get("/api/summary/results", params={"after": row["completion_sequence"]}).json()
        self.assertEqual(empty["jobs"], [])

    def test_toggle_snapshots_and_result_cursor_handles_out_of_order_completion(self):
        setting_path = "/api/summary/settings/chat-1"
        self.assertTrue(self.client.get(setting_path).json()["enabled"])
        earlier = self.submit().json()["job"]["id"]
        self.assertFalse(self.client.patch(setting_path, json={"enabled": False}).json()["enabled"])
        skipped = self.submit("lead-2").json()["job"]
        self.assertEqual(skipped["status"], "skipped")
        self.assertFalse(skipped["enabled"])
        self.assertIsNone(skipped["summary"])
        self.assertEqual(skipped["lead"]["name"], "Market Road Bookshop")
        first = self.client.get("/api/summary/results", params={"limit": 1}).json()
        self.assertEqual(first["jobs"][0]["id"], skipped["id"])

        self.assertTrue(self.service.process_next())
        self.assertFalse(self.service.process_next())
        after = self.client.get("/api/summary/results", params={"after": first["next_cursor"]}).json()
        self.assertEqual(after["jobs"][0]["id"], earlier)
        self.assertEqual(after["jobs"][0]["status"], "ready")
        self.advisor.summarize.assert_called_once()
        self.client.patch(setting_path, json={"enabled": True})
        self.assertEqual(self.submit("lead-2").json()["job"]["status"], "skipped")

    def test_invalid_citations_retry_and_only_valid_results_are_published(self):
        epoch = time.time()
        with patch("backend.lead_agents.store.time") as clock:
            clock.time.return_value = epoch
            job = self.submit().json()["job"]["id"]
            self.advisor.summarize.side_effect = [self.draft(99001), self.draft(self.evidence_sequence)]
            self.assertTrue(self.service.process_next())
            self.assertEqual(self.store.get(job).error_code, "invalid_summary_citations")
            self.assertEqual(self.store.results(0, 25).jobs, [])
            self.assertFalse(self.service.process_next())
            clock.time.return_value = epoch + 5
            self.assertTrue(self.service.process_next())
        self.assertEqual(self.store.get(job).attempts, 2)
        self.assertEqual(self.store.get(job).status, "ready")

    def test_lost_lease_closes_exhausted_job_and_returns_raw_fallback(self):
        store = SummaryStore(self.settings.db_path, self.settings.allowed_chats, lease_seconds=10, max_attempts=1)
        epoch = time.time()
        with patch("backend.lead_agents.store.time") as clock:
            clock.time.return_value = epoch
            job_id = self.submit().json()["job"]["id"]
            old = store.claim()
            clock.time.return_value = epoch + 11
            self.assertIsNone(store.claim())
            with self.assertRaises(MessageConflict):
                store.resolve(old, error_code="stale")
        row = self.client.get(f"/api/summary/jobs/{job_id}").json()
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error_code"], "summary_lease_expired")
        self.assertIsNone(row["summary"])
        self.assertEqual(self.client.get("/api/summary/results").json()["jobs"], [row])

    def test_evidence_and_results_are_scoped_to_authorized_chat(self):
        missing = self.submit(evidence=[self.evidence_sequence + 1])
        self.assertEqual(missing.status_code, 404)
        job = self.submit().json()["job"]["id"]

        other_settings = WhatsAppSettings(
            api_token="other-token", allowed_chats=frozenset({"chat-2"}), db_path=self.settings.db_path,
        )
        with TestClient(create_app(other_settings)) as other:
            other.headers["Authorization"] = "Bearer other-token"
            self.assertEqual(other.get(f"/api/summary/jobs/{job}").status_code, 403)
            self.assertEqual(other.get("/api/summary/settings/chat-1").status_code, 403)
            self.assertEqual(other.get("/api/summary/results").json()["jobs"], [])


if __name__ == "__main__":
    unittest.main()
