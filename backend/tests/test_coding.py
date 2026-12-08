import ast
import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.coding.agent import CodingAgent
from backend.coding.contracts import Adaptation
from backend.coding.service import CodingService
from backend.coding.templates import TemplateRegistry
from backend.json_fit.contracts import ExtractedRequest, Extraction
from backend.json_fit.service import JsonFitService
from backend.json_fit.store import JsonFitStore
from backend.main import WhatsAppSettings, create_app
from backend.planner.agent import PlannerAgent
from backend.planner.contracts import PlanProposal
from backend.planner.policy import PlannerPolicy
from backend.planner.service import PlannerService
from backend.planner.store import PlannerStore
from backend.scheduler.service import SchedulerService
from backend.storage import sqlite_connection
from backend.whatsapp.store import MessageConflict

FIXTURE = """LEADGEN_CONFIG = None  # leadGEN:campaign-config

def scrape(config):
    return []

def leadgen_smoke(config):
    import os
    assert "OPENAI_API_KEY" not in os.environ
    return [{
        "name": "Offline fixture",
        "source_url": config["sources"][0]["url"],
        "observed_at": "2026-11-30T09:00:00Z",
    }]
"""


class CodingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = WhatsAppSettings(
            api_token="test-token", allowed_chats=frozenset({"chat-1"}),
            db_path=self.root / "coding.sqlite3", coding_template_directory=self.root / "templates",
        )
        self.client = self.enterContext(TestClient(create_app(self.settings)))
        self.client.headers["Authorization"] = "Bearer test-token"
        self.whatsapp = self.settings.make_store()
        self.planner = PlannerStore(self.settings.db_path, self.settings.allowed_chats)
        self.store = self.settings.make_coding_store()
        self.advisor = Mock()
        self.advisor.propose.return_value = Adaptation(
            engine="playwright", profile="default", search_terms=["bookstores"], extraction_fields=["website"],
        )
        self.service = CodingService(
            self.planner, self.store, TemplateRegistry(self.settings.coding_template_directory), CodingAgent(self.advisor),
        )

    def write_template(self, *, engine="playwright", script=FIXTURE, manifest=None):
        directory = self.settings.coding_template_directory / engine
        directory.mkdir(parents=True, exist_ok=True)
        source = directory / "template.py"
        source.write_text(script, encoding="utf-8")
        (directory / "template.json").write_text(json.dumps(manifest or {}), encoding="utf-8")
        return source

    def prepare_campaign(self, *, source="https://example.com/shops"):
        response = self.client.post("/api/whatsapp/inbound", json={
            "chat_id": "chat-1", "provider_message_id": "campaign-1", "origin": "user",
            "text": "Find bookstores.",
        })
        self.assertEqual(response.status_code, 202)
        campaign_id = response.json()["message"]["id"]
        fit = JsonFitStore(self.settings.db_path, self.settings.allowed_chats)
        extractor = Mock()
        extractor.extract.return_value = Extraction(
            disposition="request", question=None, request=ExtractedRequest(
                business_type="bookstores", locations=["Lahore"], requested_sources=[source],
                lead_criteria=["public website"], runs_per_day=1, run_times_local=[], timezone=None,
                start_date_local=None, end_date_local=None, max_leads_per_run=10,
                schedule_notes=[], additional_requirements=[],
            ),
        )
        self.assertTrue(JsonFitService(self.whatsapp, fit, extractor).process_next())
        advisor = Mock()
        advisor.propose.return_value = PlanProposal(
            question=None, business_type=None, locations=[], sources=[], start_date_local=None,
            end_date_local=None, runs_per_day=None, run_times_local=[], weekdays=[],
            window_start_local=None, window_end_local=None,
        )
        self.assertTrue(PlannerService(
            self.planner, fit, self.whatsapp, PlannerAgent(advisor, PlannerPolicy()),
        ).process_next())
        return campaign_id

    def test_missing_template_waits_then_publishes_immutable_artifact_and_opens_gate(self):
        campaign = self.prepare_campaign()
        scheduler = SchedulerService(self.planner, self.settings.make_scheduler_store())
        self.assertIsNone(scheduler.reconcile()[campaign])
        self.assertTrue(self.service.process_next())
        self.assertFalse(self.service.process_next())
        self.assertEqual(self.store.job(campaign).status, "waiting_for_templates")
        self.advisor.propose.assert_not_called()
        self.assertFalse(self.planner.campaign(campaign).activation_ready)
        self.assertEqual(
            [item["status"] for item in self.client.get("/api/coding/templates").json()], ["missing", "missing"],
        )

        original = self.write_template()
        contents = original.read_bytes()
        self.advisor.propose.return_value = Adaptation(
            engine="playwright", profile="default", search_terms=["bookstores ' \\ <search>"],
            extraction_fields=["website", "website"],
        )
        self.assertTrue(self.service.process_next())
        self.assertFalse(self.service.process_next())
        job = self.client.get(f"/api/coding/campaigns/{campaign}").json()
        self.assertEqual(job["status"], "ready")
        artifact = self.client.get(f"/api/coding/artifacts/{job['artifact_reference']}").json()
        self.assertEqual(sha256(artifact["script"].encode()).hexdigest(), artifact["script_sha256"])
        self.assertEqual(artifact["config"]["sources"][0]["url"], "https://example.com/shops")
        self.assertEqual(artifact["config"]["allowed_hosts"], ["example.com"])
        self.assertEqual(artifact["config"]["extraction_fields"], ["name", "website"])
        self.assertEqual(artifact["smoke_observation_count"], 1)
        self.assertEqual(original.read_bytes(), contents)
        assignment = ast.parse(artifact["script"]).body[0]
        self.assertEqual(ast.literal_eval(assignment.value), artifact["config"])
        self.assertTrue(self.planner.campaign(campaign).activation_ready)
        self.assertIsNotNone(scheduler.reconcile()[campaign])
        self.assertEqual(
            self.client.get("/api/coding/templates", headers={"Authorization": "Bearer wrong"}).status_code, 401,
        )

    def test_fixture_source_failure_blocks_coding_until_new_template_revision(self):
        campaign = self.prepare_campaign()
        self.write_template(script=FIXTURE.replace('config["sources"][0]["url"]', '"https://example.net/other"'))
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.store.job(campaign).error_code, "smoke_source_scope")
        self.assertEqual(self.store.job(campaign).status, "failed")
        self.assertEqual(self.client.get("/api/coding/artifacts/missing").status_code, 404)
        receipt = next(item for item in self.planner.campaign(campaign).handoffs if item.consumer == "coding")
        self.assertEqual(receipt.status, "failed")
        self.assertFalse(self.service.process_next())
        self.write_template()
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.store.job(campaign).status, "ready")

    def test_named_source_uses_registered_selenium_alias(self):
        campaign = self.prepare_campaign(source="Bookseller directory")
        self.write_template(engine="selenium")
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.store.job(campaign).error_code, "no_compatible_template")
        self.advisor.propose.assert_not_called()
        self.write_template(engine="selenium", manifest={
            "profiles": ["directory"], "allowed_hosts": ["example.com"],
            "source_aliases": {"bookseller directory": "https://example.com/list"},
        })
        self.advisor.propose.return_value = Adaptation(
            engine="selenium", profile="directory", search_terms=[], extraction_fields=[],
        )
        self.assertTrue(self.service.process_next())
        artifact = self.store.artifact(self.store.job(campaign).artifact_reference)
        self.assertEqual(artifact.engine, "selenium")
        self.assertEqual(artifact.config.sources[0].reference, "Bookseller directory")
        self.assertEqual(artifact.config.sources[0].url, "https://example.com/list")

    def test_smoke_blocks_network_and_failed_job_can_be_requeued(self):
        campaign = self.prepare_campaign()
        self.write_template(script=FIXTURE.replace("    import os", "    import socket\n    socket.socket()\n    import os"))
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.store.job(campaign).error_code, "smoke_execution")
        retry = self.client.post(f"/api/coding/campaigns/{campaign}/retry")
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json()["attempts"], 0)
        self.write_template()
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.store.job(campaign).status, "ready")
        self.assertEqual(self.client.post(f"/api/coding/campaigns/{campaign}/retry").status_code, 409)

    def test_lost_receipt_rolls_back_artifact_and_success_state(self):
        campaign = self.prepare_campaign()
        self.write_template()
        with patch.object(self.planner, "report", side_effect=MessageConflict("receipt conflict")):
            self.assertTrue(self.service.process_next())
        self.assertEqual(self.store.job(campaign).status, "preparing")
        with sqlite_connection(self.settings.db_path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM scraper_artifacts").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
