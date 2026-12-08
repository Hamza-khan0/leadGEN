import unittest
from unittest.mock import Mock

from pydantic import ValidationError

from backend.drafting.agent import DraftingAgent
from backend.drafting.contracts import DraftingRequest, DraftProposal
from backend.drafting.service import DraftingService
from backend.drafting.store import DraftingStore
from backend.tests import test_summary


class DraftingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_summary.SummaryTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.client = self.fixture.client
        self.store = self.fixture.settings.make_drafting_store()
        self.advisor = Mock()
        self.advisor.draft.return_value = DraftProposal(
            message="Hi Market Road Bookshop, I’m Sara from Book Supply. Would you be open to a short conversation about wholesale orders?",
            evidence_sequences=[self.fixture.evidence_sequence],
        )
        self.service = DraftingService(self.store, DraftingAgent(self.advisor))

    def payload(self, lead_id="lead-1", **extra):
        return {
            "campaign_id": self.fixture.campaign, "lead_id": lead_id,
            "lead": {"name": "Market Road Bookshop", "business_email": "public@example.com"},
            "observation_sequences": [self.fixture.evidence_sequence],
            **extra,
        }

    def test_draft_uses_context_and_saved_evidence_and_has_no_outbound_side_effect(self):
        context = {
            "sender_name": "Sara", "sender_business": "Book Supply", "purpose": "Discuss wholesale orders",
            "language": "English", "tone": "friendly",
        }
        submission = self.client.post("/api/drafting/jobs", json=self.payload(context=context))
        self.assertEqual(submission.status_code, 202, submission.text)
        job = submission.json()["job"]
        self.assertEqual(job["context"], context)
        self.assertTrue(self.service.process_next())
        self.assertFalse(self.service.process_next())
        self.advisor.draft.assert_called_once()
        model_input = self.advisor.draft.call_args.args[0]
        self.assertEqual(model_input["drafting_context"], context)
        self.assertNotIn("public@example.com", str(model_input))

        result = self.client.get(f"/api/drafting/jobs/{job['id']}").json()
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["inbound_id"], self.fixture.campaign)
        self.assertTrue(result["draft"]["requires_review"])
        self.assertEqual(result["draft"]["citations"], [{
            "observation_sequence": self.fixture.evidence_sequence, "source_url": "https://example.com",
        }])
        feed = self.client.get("/api/drafting/results").json()
        self.assertEqual(feed["jobs"], [result])
        self.assertEqual(feed["next_cursor"], result["completion_sequence"])
        self.assertEqual(self.client.get("/api/drafting/results", params={"after": feed["next_cursor"]}).json()["jobs"], [])
        outbox = self.fixture.settings.make_store()
        self.assertEqual(outbox.claim("outbound").message.kind, "confirmation")
        self.assertIsNone(outbox.claim("outbound"))

    def test_drafting_toggle_does_not_change_summary_and_skips_model(self):
        path = "/api/drafting/settings/chat-1"
        self.assertTrue(self.client.get(path).json()["enabled"])
        self.assertFalse(self.client.patch(path, json={"enabled": False}).json()["enabled"])
        self.assertTrue(self.client.get("/api/summary/settings/chat-1").json()["enabled"])

        skipped = self.store.submit(DraftingRequest.model_validate(self.payload())).job
        self.assertEqual(skipped.status, "skipped")
        self.assertIsNone(skipped.draft)
        self.assertEqual(skipped.lead.name, "Market Road Bookshop")
        self.assertEqual(self.client.get("/api/drafting/results").json()["jobs"][0]["id"], skipped.id)
        self.assertFalse(self.service.process_next())
        self.advisor.draft.assert_not_called()

        summary = self.fixture.submit().json()["job"]
        self.assertEqual(summary["status"], "queued")
        self.assertTrue(self.fixture.service.process_next())
        self.assertEqual(self.fixture.store.get(summary["id"]).status, "ready")
        self.client.patch(path, json={"enabled": True})
        duplicate = self.client.post("/api/drafting/jobs", json=self.payload())
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertEqual(duplicate.json()["job"]["id"], skipped.id)

    def test_invalid_model_citations_fail_with_raw_fallback_after_attempt_limit(self):
        submitted = self.client.post("/api/drafting/jobs", json=self.payload()).json()["job"]
        self.advisor.draft.return_value = DraftProposal(message="Hello, would you be open to a quick chat?", evidence_sequences=[9999])
        settings = self.fixture.settings
        store = DraftingStore(settings.db_path, settings.allowed_chats, max_attempts=1)
        self.assertTrue(DraftingService(store, DraftingAgent(self.advisor)).process_next())
        result = store.get(submitted["id"])
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error_code, "invalid_drafting_citations")
        self.assertIsNone(result.draft)
        self.assertEqual(result.lead.name, "Market Road Bookshop")
        self.assertEqual(store.results(0, 25).jobs, [result])

    def test_draft_body_requires_short_plain_text(self):
        for message in ("   ", "x" * 481, "Please visit https://example.com"):
            with self.subTest(message=message[:25]), self.assertRaises(ValidationError):
                DraftProposal(message=message, evidence_sequences=[self.fixture.evidence_sequence])


if __name__ == "__main__":
    unittest.main()
