import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from backend.drafting.agent import DraftingAgent
from backend.drafting.contracts import DraftProposal
from backend.drafting.service import DraftingService
from backend.leads.store import LeadStore
from backend.scraper.service import ScraperService
from backend.scraper.store import ObservationStore
from backend.storage import initialize_database, sqlite_connection
from backend.summary.agent import SummaryAgent
from backend.summary.contracts import SummaryDraft
from backend.summary.service import SummaryService
from backend.tests import test_scheduler
from backend.whatsapp.delivery import BridgeOutcome, OutboundDelivery


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_scheduler.SchedulerTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.settings = self.fixture.settings
        self.client = self.fixture.client
        self.campaign = self.fixture.create_plan()
        self.fixture.service.reconcile()
        self.fixture.ready_scraper(self.campaign)
        self.packaging = self.settings.make_packaging_store()
        self.leads = LeadStore(self.packaging)
        self.runtime = Mock()
        self.scraper = ScraperService(
            self.fixture.store, self.settings.make_coding_store(),
            ObservationStore(self.settings.db_path, self.settings.allowed_chats), self.runtime,
        )

    def collect(self, hour, businesses):
        self.fixture.set_clock(hour)
        self.fixture.service.reconcile()
        self.runtime.execute.return_value = [
            {"source_url": "https://example.com", "observed_at": self.fixture.now.isoformat(),
             "location": "Lahore", "name": name, **extra}
            for name, extra in businesses
        ]
        self.assertTrue(self.scraper.process_next())

    def test_whatsapp_request_reaches_same_chat_with_both_agents_and_a_receipt(self):
        self.collect(9, [("Market Road Bookshop", {"business_email": "shop@example.com"})])
        self.assertTrue(self.leads.ingest())
        with ThreadPoolExecutor(max_workers=2) as pool:
            forwarded = list(pool.map(lambda _: self.leads.forward_next(), range(2)))
        self.assertEqual(sorted(forwarded), [False, True])
        lead = self.client.get("/api/leads", params={"search": "market", "campaign_id": self.campaign}).json()["leads"][0]
        detail_path = f"/api/leads/{lead['id']}"
        detail = self.client.get(detail_path).json()
        evidence, = detail["observations"]
        package = detail["package"]
        self.assertEqual(package["campaign_id"], self.campaign)
        self.assertEqual(package["status"], "waiting")
        self.assertEqual(package["chat_id"], "chat-1")
        self.assertEqual(evidence["campaign_id"], self.campaign)
        wrong = self.client.post("/api/packaging/jobs", json={
            "campaign_id": self.campaign, "lead_id": "another-id",
            "lead": lead["lead"], "observation_sequences": [evidence["sequence"]],
        })
        self.assertEqual(wrong.status_code, 409)
        self.assertEqual(self.client.get("/api/leads", params={"chat_id": "outside"}).status_code, 403)
        campaign_page = self.client.get("/api/campaigns").json()
        self.assertEqual(campaign_page["campaigns"][0]["schedule"]["status"], "active")
        run_page = self.client.get(f"/api/campaigns/{self.campaign}/runs").json()
        self.assertEqual(run_page["runs"][0]["status"], "succeeded")

        summary = Mock()
        summary.summarize.return_value = SummaryDraft(
            summary="The lead is a bookshop in Lahore.", match_status="supported",
            match_reason="The business listing identifies a bookshop.", evidence_sequences=[evidence["sequence"]],
        )
        draft = Mock()
        draft.draft.return_value = DraftProposal(
            message="Hello, may I ask about your wholesale books?", evidence_sequences=[evidence["sequence"]],
        )
        self.assertTrue(SummaryService(self.settings.make_summary_store(), SummaryAgent(summary)).process_next())
        self.assertTrue(DraftingService(self.settings.make_drafting_store(), DraftingAgent(draft)).process_next())
        self.assertTrue(self.packaging.process_next())
        finalized = self.client.get(detail_path).json()["package"]
        self.assertIn("The lead is a bookshop in Lahore.", finalized["payload"])
        self.assertIn("Hello, may I ask about your wholesale books?", finalized["payload"])

        transport = Mock()
        transport.ready.return_value = True
        transport.send.return_value = BridgeOutcome(outcome="sent", provider_message_id="fixture-receipt")
        delivery = OutboundDelivery(self.settings.make_store(), transport)
        completed = delivery.dispatch(finalized["outbound_message_id"])
        sent = transport.send.call_args.args[0]
        self.assertEqual(sent.message.chat_id, "chat-1")
        self.assertEqual(sent.text, finalized["payload"])
        self.assertEqual(completed.provider_message_id, "fixture-receipt")
        self.assertEqual(delivery.dispatch(finalized["outbound_message_id"]), completed)
        self.assertEqual(transport.send.call_count, 1)
        self.assertEqual(self.client.get(detail_path).json()["package"]["outbound_status"], "completed")
        stats = self.client.get("/api/dashboard/stats", params={"chat_id": "chat-1"}).json()
        self.assertEqual(stats, {"leads": 1, "active_campaigns": 1, "pending": 0, "delivered": 1})
        records = self.client.get("/api/packaging/jobs", params={"delivery": "delivered"}).json()["jobs"]
        self.assertEqual([row["id"] for row in records], [finalized["id"]])
        self.assertEqual(self.client.get("/api/packaging/jobs", params={"delivery": "pending"}).json()["jobs"], [])
        refused = self.client.get("/api/dashboard/stats", headers={"X-LeadGEN-Dashboard-Scope": "different"})
        self.assertEqual(refused.status_code, 403)

        self.collect(10, [(" market road bookshop ", {"business_email": "shop@example.com"})])
        self.assertTrue(self.leads.ingest())
        self.assertFalse(self.leads.forward_next())
        self.assertEqual(len(self.client.get(detail_path).json()["observations"]), 2)
        self.assertEqual(len(self.client.get("/api/packaging/jobs").json()["jobs"]), 1)

    def test_fiftieth_observation_merges_and_suppresses_the_extra_queued_package(self):
        changed = self.client.patch("/api/settings", params={"chat_id": "chat-1"}, json={
            "summary": False, "drafting": False,
        })
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertFalse(self.client.get("/api/summary/settings/chat-1").json()["enabled"])
        self.assertFalse(self.client.get("/api/drafting/settings/chat-1").json()["enabled"])
        self.assertEqual(self.client.patch("/api/settings", params={"chat_id": "outside"}, json={"summary": False}).status_code, 403)
        self.assertEqual(self.client.patch("/api/settings", params={"chat_id": "chat-1"}, json={}).status_code, 422)

        contact = {"website": "https://bookshop.example"}
        self.collect(9, [("Market Road Bookshop Ltd", contact)] + [(f"Shop {n}", {}) for n in range(19)])
        self.assertTrue(self.leads.ingest())
        while self.leads.forward_next():
            pass
        self.collect(10, [("Market Road Bookshop Limited", contact)] + [(f"Shop {n}", {}) for n in range(19, 38)])
        self.assertTrue(self.leads.ingest())
        while self.leads.forward_next():
            pass
        rows = self.client.get("/api/leads", params={"search": "Market Road"}).json()["leads"]
        original, alias = rows
        alias_package = self.packaging.get(alias["package_id"])
        self.assertEqual(alias_package.outbound_status, "queued")

        initialize_database(self.settings.db_path)
        self.leads = LeadStore(self.settings.make_packaging_store())
        self.collect(11, [(f"Shop {n}", {}) for n in range(38, 48)])
        self.assertTrue(self.leads.ingest())
        self.assertFalse(self.leads.ingest())
        rows = self.client.get("/api/leads", params={"search": "Market Road"}).json()["leads"]
        self.assertEqual([lead["id"] for lead in rows], [original["id"]])
        detail = self.client.get(f"/api/leads/{alias['id']}").json()
        self.assertEqual(detail["requested_id"], alias["id"])
        self.assertEqual(detail["id"], original["id"])
        self.assertEqual(len(detail["observations"]), 2)
        self.assertEqual(self.packaging.get(alias_package.id).outbound_error_code, "canonical_duplicate")
        self.assertEqual(self.packaging.get(original["package_id"]).outbound_status, "queued")
        with sqlite_connection(self.settings.db_path) as connection:
            self.assertEqual(connection.execute("SELECT entries_since_review FROM lead_ingest_state").fetchone()[0], 0)
            self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())
