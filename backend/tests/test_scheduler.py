import tempfile
import unittest
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.json_fit.contracts import ExtractedRequest, Extraction
from backend.json_fit.service import JsonFitService
from backend.json_fit.store import JsonFitStore
from backend.main import WhatsAppSettings, create_app
from backend.planner.agent import PlannerAgent
from backend.planner.contracts import PlanProposal, schedule_reference
from backend.planner.policy import PlannerPolicy
from backend.planner.service import PlannerService
from backend.planner.store import PlannerStore
from backend.scheduler.service import SchedulerEngine, SchedulerService
from backend.scheduler.store import SchedulerStore
from backend.storage import initialize_database, sqlite_connection
from backend.tests.coding_fixture import publish_fixture


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = WhatsAppSettings(
            api_token="test-token", allowed_chats=frozenset({"chat-1"}),
            db_path=Path(temp.name) / "scheduler.sqlite3", scheduler_lease_seconds=10,
            scheduler_max_attempts=2, coding_template_directory=Path(temp.name) / "templates",
        )
        self.client = self.enterContext(TestClient(create_app(self.settings)))
        self.client.headers["Authorization"] = "Bearer test-token"
        self.clock = self.enterContext(patch("backend.scheduler.store.utc_now"))
        self.planner_clock = self.enterContext(patch("backend.planner.store.time"))
        tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)
        self.base = datetime.combine(tomorrow, time.min, timezone.utc)
        self.set_clock(8, 45)
        self.whatsapp = self.settings.make_store()
        self.planner = PlannerStore(self.settings.db_path, self.settings.allowed_chats)
        self.store = self.settings.make_scheduler_store()
        self.service = SchedulerService(self.planner, self.store)

    def set_clock(self, hour, minute=0, second=0):
        self.now = self.base + timedelta(hours=hour, minutes=minute, seconds=second)
        self.clock.return_value = self.now
        self.planner_clock.time.return_value = self.now.timestamp()

    def create_plan(self, *, source_url="https://example.com"):
        response = self.client.post("/api/whatsapp/inbound", json={
            "chat_id": "chat-1", "provider_message_id": "source-1", "origin": "user", "text": "Find bookstores.",
        })
        self.assertEqual(response.status_code, 202)
        campaign_id = response.json()["message"]["id"]
        fit = JsonFitStore(self.settings.db_path, self.settings.allowed_chats)
        extractor = Mock()
        extractor.extract.return_value = Extraction(
            disposition="request", question=None,
            request=ExtractedRequest(
                business_type="bookstores", locations=[], requested_sources=[source_url],
                lead_criteria=[], runs_per_day=3, run_times_local=["09:00", "10:00", "11:00"], timezone="UTC",
                start_date_local=self.base.date(), end_date_local=self.base.date(), max_leads_per_run=20,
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
        agent = PlannerAgent(advisor, PlannerPolicy(default_timezone="UTC"))
        self.assertTrue(PlannerService(self.planner, fit, self.whatsapp, agent).process_next())
        return campaign_id

    def ready_scraper(self, campaign_id):
        return publish_fixture(self.settings, self.planner, campaign_id)

    def claim(self):
        response = self.client.post("/api/scheduler/runs/claim")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_inbox_to_planner_to_artifact_and_scheduled_run(self):
        campaign = self.create_plan()
        self.assertEqual(self.client.get(f"/api/whatsapp/inbound/{campaign}").json()["status"], "completed")
        self.assertEqual(self.client.get(f"/api/json-fit/requests/{campaign}").json()["status"], "ready")
        self.assertEqual(self.client.get(f"/api/planner/requests/{campaign}").json()["campaign_id"], campaign)
        unbacked_schedule = self.client.put(f"/api/planner/handoffs/scheduler/{campaign}", json={
            "plan_version": 1, "status": "ready", "reference": schedule_reference(campaign, 1),
        })
        self.assertEqual(unbacked_schedule.status_code, 409)
        self.assertIsNone(self.service.reconcile()[campaign])
        staged = self.client.get(f"/api/scheduler/campaigns/{campaign}").json()
        self.assertEqual(staged["status"], "staged")
        self.assertEqual(self.client.get("/api/planner/handoffs/scheduler").json()["campaigns"], [])

        self.set_clock(9, 30)
        self.service.reconcile()
        self.assertEqual(self.client.post("/api/scheduler/runs/claim").status_code, 204)
        unbacked_artifact = self.client.put(f"/api/planner/handoffs/coding/{campaign}", json={
            "plan_version": 1, "status": "ready", "reference": "missing-artifact",
        })
        self.assertEqual(unbacked_artifact.status_code, 409)
        reference = self.ready_scraper(campaign)
        self.assertEqual(self.service.reconcile()[campaign], self.base + timedelta(hours=10))
        self.set_clock(10)
        self.service.reconcile()
        work = self.claim()
        run_id = work["run"]["id"]
        self.assertEqual(work["run"]["scraper_reference"], reference)
        artifact = self.client.get(f"/api/coding/artifacts/{reference}").json()
        self.assertEqual(artifact["campaign_id"], campaign)
        self.assertEqual(artifact["plan_version"], work["run"]["plan_version"])
        self.assertEqual(sha256(artifact["script"].encode()).hexdigest(), artifact["script_sha256"])
        self.assertEqual(work["plan"]["sources"][0]["reference"], "https://example.com")
        self.assertEqual(self.client.post("/api/scheduler/runs/claim").status_code, 204)

        self.set_clock(10, 0, 4)
        url = f"/api/scheduler/runs/{run_id}"
        self.assertEqual(self.client.post(url + "/heartbeat", json={"claim_token": "wrong"}).status_code, 409)
        response = self.client.post(url + "/heartbeat", json={"claim_token": work["claim_token"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertGreater(response.json()["lease_expires_at"], work["lease_expires_at"])

        payload = {
            "claim_token": work["claim_token"], "outcome": "succeeded",
            "counts": {"discovered": 0, "added": 0, "matched": 0},
        }
        for _ in range(2):
            response = self.client.post(url + "/result", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "succeeded")
        self.assertEqual(self.client.get(url).json()["counts"], payload["counts"])
        confirmation = self.client.post("/api/whatsapp/outbound/claim").json()
        self.assertEqual(confirmation["message"]["chat_id"], "chat-1")
        self.assertEqual(confirmation["message"]["inbound_id"], campaign)
        result_url = f"/api/whatsapp/outbound/{confirmation['message']['id']}/result"
        result = self.client.post(result_url, json={
            "claim_token": confirmation["claim_token"], "outcome": "sent", "provider_message_id": "test-receipt",
        })
        self.assertEqual(result.json()["status"], "completed")
        self.assertEqual(
            self.client.get(url, headers={"Authorization": "Bearer wrong"}).status_code, 401,
        )

    def test_restart_coalesces_missed_slots_and_skips_overlap_and_expired_pending_work(self):
        campaign = self.create_plan()
        self.ready_scraper(campaign)
        self.assertEqual(self.service.reconcile()[campaign], self.base + timedelta(hours=9))

        self.set_clock(10, 15)
        restarted = SchedulerService(
            PlannerStore(self.settings.db_path, self.settings.allowed_chats),
            self.settings.make_scheduler_store(),
        )
        self.assertEqual(restarted.reconcile()[campaign], self.base + timedelta(hours=11))
        restarted.reconcile()
        runs = self.store.list_runs(0, 25, campaign).runs
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].scheduled_at, self.base + timedelta(hours=10))
        self.assertEqual(runs[0].coalesced_slots, 1)

        self.set_clock(11)
        self.assertIsNone(restarted.reconcile()[campaign])
        history = self.client.get("/api/scheduler/runs", params={"campaign_id": campaign}).json()["runs"]
        self.assertEqual([run["status"] for run in history], ["queued", "skipped"])
        self.assertEqual(history[1]["error_code"], "previous_run_in_flight")
        self.set_clock(24)
        restarted.reconcile()
        self.assertEqual(self.client.post("/api/scheduler/runs/claim").status_code, 204)
        self.assertEqual(self.store.run(runs[0].id).error_code, "campaign_window_ended")

    def test_retry_is_bounded_and_expired_leases_are_rejected(self):
        campaign = self.create_plan()
        self.ready_scraper(campaign)
        self.service.reconcile()
        self.set_clock(9)
        self.service.reconcile()
        work = self.claim()
        retry_url = f"/api/scheduler/runs/{work['run']['id']}/result"
        response = self.client.post(retry_url, json={
            "claim_token": work["claim_token"], "outcome": "retry", "error_code": "transient",
        })
        self.assertEqual(response.json()["status"], "queued")
        self.assertEqual(self.client.post("/api/scheduler/runs/claim").status_code, 204)

        self.set_clock(9, 0, 5)
        retried = self.claim()
        self.assertEqual(retried["run"]["attempts"], 2)
        response = self.client.post(retry_url, json={
            "claim_token": retried["claim_token"], "outcome": "retry", "error_code": "transient",
        })
        self.assertEqual(response.json()["status"], "failed")
        self.set_clock(10)
        self.service.reconcile()
        lost = self.claim()
        self.set_clock(10, 0, 11)
        SchedulerStore(self.settings.db_path, frozenset({"other-chat"})).sweep()
        self.assertEqual(self.store.run(lost["run"]["id"]).status, "running")
        self.service.reconcile()
        self.assertEqual(self.store.run(lost["run"]["id"]).error_code, "run_lease_expired")
        self.assertEqual(self.client.post(f"/api/scheduler/runs/{lost['run']['id']}/heartbeat", json={
            "claim_token": lost["claim_token"],
        }).status_code, 409)

    def test_failed_coding_handoff_blocks_until_recovered(self):
        campaign = self.create_plan()
        response = self.client.put(f"/api/planner/handoffs/coding/{campaign}", json={
            "plan_version": 1, "status": "failed", "error_code": "invalid_scraper",
        })
        self.assertEqual(response.status_code, 200)
        self.service.reconcile()
        self.assertEqual(self.store.schedule(campaign).status, "blocked")
        self.ready_scraper(campaign)
        self.service.reconcile()
        self.assertEqual(self.store.schedule(campaign).status, "active")


    def test_upgrade_reopens_unbacked_receipts_and_keeps_legacy_run_history(self):
        campaign = self.create_plan()
        self.service.reconcile()
        epoch = self.now.timestamp()
        with sqlite_connection(self.settings.db_path, write=True) as connection:
            connection.execute(
                """
                UPDATE planner_handoffs SET status = 'ready', reference = 'legacy-artifact'
                WHERE campaign_id = ? AND consumer = 'coding'
                """,
                (campaign,),
            )
            connection.execute(
                """
                UPDATE campaign_schedules SET status = 'active', activated_at = ?, next_run_at = ?
                WHERE campaign_id = ?
                """,
                (epoch, epoch, campaign),
            )
            connection.execute(
                """
                INSERT INTO scraper_runs (id, campaign_id, plan_version, scraper_reference, scheduled_at,
                    status, available_at, created_at, updated_at)
                VALUES ('legacy-run', ?, 1, 'legacy-artifact', ?, 'queued', ?, ?, ?)
                """,
                (campaign, epoch, epoch, epoch, epoch),
            )
        self.assertEqual(self.client.post("/api/scheduler/runs/claim").status_code, 204)

        initialize_database(self.settings.db_path)
        record = self.planner.campaign(campaign)
        self.assertFalse(record.activation_ready)
        self.assertEqual({item.consumer: item.status for item in record.handoffs}, {
            "scheduler": "ready", "coding": "pending",
        })
        self.assertEqual(self.store.schedule(campaign).status, "staged")
        self.assertEqual(self.store.run("legacy-run").status, "skipped")
        self.assertEqual(self.store.run("legacy-run").error_code, "scraper_artifact_unavailable")


class APSTimerTest(unittest.TestCase):
    def test_date_trigger_arms_next_slot_without_waiting_for_reconciliation_poll(self):
        finished = Event()
        service = Mock()
        due = datetime.now(timezone.utc) + timedelta(seconds=0.3)
        service.reconcile.return_value = {"campaign-id": due}
        invocations = []

        def advance(campaign_id):
            invocations.append(campaign_id)
            if len(invocations) == 1:
                return datetime.now(timezone.utc) + timedelta(seconds=0.3)
            finished.set()
            return None

        service.schedules.advance.side_effect = advance
        engine = SchedulerEngine(service, poll_seconds=60)
        engine.start()
        try:
            self.assertTrue(finished.wait(timeout=5))
            self.assertEqual(invocations, ["campaign-id", "campaign-id"])
        finally:
            engine.shutdown()


if __name__ == "__main__":
    unittest.main()
