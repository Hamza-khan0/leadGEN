import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.tests.coding_fixture import publish_fixture
from backend.json_fit.contracts import ExtractedRequest, Extraction
from backend.json_fit.service import JsonFitService
from backend.json_fit.store import JsonFitStore
from backend.main import WhatsAppSettings, create_app
from backend.openai_structured import RetryExtraction
from backend.planner.agent import PlannerAgent
from backend.planner.contracts import PlanProposal
from backend.planner.policy import ClarificationNeeded, PlannerPolicy, make_plan, resolve_timezone
from backend.planner.service import PlannerService
from backend.planner.store import PlannerStore
from backend.whatsapp.store import MessageConflict


def extracted(**overrides):
    fields = dict(
        business_type="bookshops", locations=["Lahore"],
        requested_sources=["https://example.com/shops"], lead_criteria=["public business email"],
        runs_per_day=None, run_times_local=[], timezone=None, start_date_local=None,
        end_date_local=None, max_leads_per_run=None, schedule_notes=[], additional_requirements=[],
    )
    return Extraction(
        disposition="request",
        request=ExtractedRequest.model_validate(fields | overrides),
        question=None,
    )


def proposal(**overrides):
    fields = dict(
        question=None, business_type=None, locations=[], sources=[], start_date_local=None,
        end_date_local=None, runs_per_day=None, run_times_local=[], weekdays=[],
        window_start_local=None, window_end_local=None,
    )
    return PlanProposal.model_validate(fields | overrides)


class PlannerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.settings = WhatsAppSettings(
            api_token="test-token", allowed_chats=frozenset({"chat-1", "chat-2"}),
            db_path=Path(temporary.name) / "planner.sqlite3", lease_seconds=10, max_attempts=3,
            coding_template_directory=Path(temporary.name) / "templates",
        )
        self.client = self.enterContext(TestClient(create_app(self.settings)))
        self.client.headers["Authorization"] = "Bearer test-token"
        self.inbox = self.settings.make_store()
        self.fit = JsonFitStore(self.settings.db_path, self.settings.allowed_chats)
        self.store = PlannerStore(
            self.settings.db_path, self.settings.allowed_chats, lease_seconds=10, max_attempts=3,
        )
        self.extractor = Mock()
        self.parser = JsonFitService(self.inbox, self.fit, self.extractor)
        self.advisor = Mock()
        self.advisor.propose.return_value = proposal()
        self.agent = PlannerAgent(self.advisor, PlannerPolicy(default_timezone="UTC"))
        self.service = PlannerService(self.store, self.fit, self.inbox, self.agent)

    def parse(self, provider_id, text, result, chat="chat-1"):
        response = self.client.post("/api/whatsapp/inbound", json=dict(
            chat_id=chat, provider_message_id=provider_id, origin="user", text=text,
        ))
        self.assertEqual(response.status_code, 202, response.text)
        self.extractor.extract.return_value = result
        self.assertTrue(self.parser.process_next())
        return response.json()["message"]["id"]

    def test_explicit_request_and_independent_handoffs(self):
        start = datetime.now(timezone.utc).date() + timedelta(days=2)
        end = start + timedelta(days=3)
        inbound_id = self.parse("in-1", "Find bookshops.", extracted(
            run_times_local=["10:30", "16:00"], runs_per_day=2, timezone="UTC+05:00",
            start_date_local=start, end_date_local=end, max_leads_per_run=24,
        ))
        self.advisor.propose.return_value = proposal(
            business_type="wrong", locations=["wrong"],
            sources=[{"reference": "Other directory", "reason": "A model suggestion."}],
        )

        self.assertTrue(self.service.process_next())
        self.assertFalse(self.service.process_next())
        job = self.client.get(f"/api/planner/requests/{inbound_id}").json()
        campaign_id = job["campaign_id"]
        self.assertEqual(job["status"], "planned")
        record = self.client.get(f"/api/planner/campaigns/{campaign_id}").json()
        plan = record["plan"]
        self.assertEqual(plan["business_type"], "bookshops")
        self.assertEqual(plan["locations"], ["Lahore"])
        self.assertEqual(plan["sources"][0]["reference"], "https://example.com/shops")
        self.assertEqual(plan["max_leads_per_run"], 24)
        self.assertEqual(plan["schedule"]["run_times_local"], ["10:30", "16:00"])
        self.assertEqual(plan["schedule"]["end_date_local"], end.isoformat())
        self.assertEqual(plan["schedule"]["first_run_at_utc"], f"{start}T05:30:00Z")
        self.assertFalse(record["activation_ready"])

        message = self.inbox.claim("outbound")
        self.assertEqual(message.message.chat_id, "chat-1")
        self.assertEqual(message.message.kind, "confirmation")
        self.assertIn("https://example.com/shops", message.text)
        self.assertIsNone(self.inbox.claim("outbound"))

        for consumer in ("scheduler", "coding"):
            queue = self.client.get(f"/api/planner/handoffs/{consumer}").json()
            self.assertEqual(queue["campaigns"][0]["campaign_id"], campaign_id)
            self.assertEqual(
                self.client.get(f"/api/planner/handoffs/{consumer}?after={queue['next_cursor']}").json()["campaigns"],
                [],
            )

        scheduler = f"/api/planner/handoffs/scheduler/{campaign_id}"
        coding = f"/api/planner/handoffs/coding/{campaign_id}"
        reference = self.settings.make_scheduler_store().stage(self.store.campaign(campaign_id))
        schedule_receipt = {"plan_version": 1, "status": "ready", "reference": reference}
        self.assertFalse(self.client.put(scheduler, json=schedule_receipt).json()["activation_ready"])
        self.assertEqual(self.client.get("/api/planner/handoffs/scheduler").json()["campaigns"], [])
        self.assertEqual(self.client.put(scheduler, json=schedule_receipt).status_code, 200)
        self.assertEqual(
            self.client.put(scheduler, json=schedule_receipt | {"reference": "different"}).status_code, 409,
        )
        failed = self.client.put(coding, json={"plan_version": 1, "status": "failed", "error_code": "template_error"})
        self.assertFalse(failed.json()["activation_ready"])
        reference = publish_fixture(self.settings, self.store, campaign_id)
        active = self.client.put(coding, json={"plan_version": 1, "status": "ready", "reference": reference})
        self.assertTrue(active.json()["activation_ready"])
        self.assertEqual(
            self.client.get("/api/planner/campaigns", headers={"Authorization": "Bearer wrong"}).status_code, 401,
        )

    def test_planner_clarification_reenters_json_fit_and_preserves_campaign_identity(self):
        original = self.parse("in-1", "Find leads around Lahore.", extracted(business_type=None))
        self.assertTrue(self.service.process_next())
        job = self.client.get(f"/api/planner/requests/{original}").json()
        self.assertEqual(job["status"], "needs_clarification")
        self.assertEqual(self.client.get("/api/planner/campaigns").json()["campaigns"], [])
        pending = self.inbox.claim("outbound")
        self.assertIn(f"FIT-{original}", pending.text)
        self.assertEqual(pending.message.chat_id, "chat-1")

        wrong_chat = self.parse("in-2", f"FIT-{original} Bookshops", extracted(), chat="chat-2")
        self.assertEqual(self.fit.get(wrong_chat).status, "invalid_reference")
        followup = self.parse("in-3", f"FIT-{original} Bookshops", extracted(requested_sources=[]))
        record = self.fit.get(followup)
        self.assertEqual(record.parent_inbound_id, original)
        self.assertEqual(record.root_inbound_id, original)
        self.advisor.propose.return_value = proposal(
            sources=[{"reference": "Public bookseller directory", "reason": "Lists booksellers by city."}],
        )
        self.assertTrue(self.service.process_next())
        campaign = self.client.get(f"/api/planner/campaigns/{original}").json()
        self.assertEqual(campaign["inbound_id"], followup)
        original_job = self.client.get(f"/api/planner/requests/{original}").json()
        self.assertEqual(original_job["reply_inbound_id"], followup)
        self.assertEqual(original_job["campaign_id"], original)
        self.assertEqual(campaign["plan"]["sources"][0]["origin"], "planner")
        self.assertEqual(campaign["plan"]["schedule"]["runs_per_day"], 1)
        self.assertEqual(campaign["plan"]["schedule"]["run_times_local"], ["09:00"])
        self.assertFalse(self.service.process_next())

    def test_claims_are_exclusive_and_expired_leases_recover(self):
        inbound = self.parse("in-1", "Find bookshops.", extracted())
        epoch = time.time()
        with patch("backend.planner.store.time") as clock:
            clock.time.return_value = epoch
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: self.store.claim(), range(2)))
            claims = [claim for claim in results if claim is not None]
            self.assertEqual(len(claims), 1)
            clock.time.return_value = epoch + 11
            recovered = self.store.claim()
            self.assertEqual(recovered.inbound_id, inbound)
            self.assertNotEqual(recovered.token, claims[0].token)
            with self.assertRaises(MessageConflict):
                self.store.retry(claims[0], "stale")

    def test_model_retry_and_failed_confirmation_rollback(self):
        inbound = self.parse("in-1", "Find bookshops.", extracted())
        self.advisor.propose.side_effect = [RetryExtraction("model_unavailable"), proposal(), proposal()]
        epoch = time.time()
        with patch("backend.planner.store.time") as clock:
            clock.time.return_value = epoch
            self.assertTrue(self.service.process_next())
            self.assertEqual(self.store.job(inbound).status, "retry")
            self.assertFalse(self.service.process_next())
            clock.time.return_value = epoch + 5
            with patch.object(self.inbox, "enqueue", side_effect=MessageConflict("outbox write failed")):
                self.assertTrue(self.service.process_next())
            self.assertEqual(self.store.job(inbound).status, "planning")
            self.assertEqual(self.store.list_campaigns(0, 10).campaigns, [])
            clock.time.return_value = epoch + 16
            self.assertTrue(self.service.process_next())
        self.assertEqual(self.store.job(inbound).status, "planned")


class ScheduleTests(unittest.TestCase):
    def test_relative_notes_apply_weekdays_and_window(self):
        request = extracted(
            runs_per_day=3, timezone="Asia/Karachi", schedule_notes=["weekdays next week 10 AM to 4 PM"],
        ).request
        plan = make_plan(
            request, proposal(
                start_date_local="2026-12-07", end_date_local="2026-12-13", weekdays=[1, 2, 3, 4, 5],
                window_start_local="10:00", window_end_local="16:00",
            ),
            PlannerPolicy(), datetime(2026, 11, 30, tzinfo=timezone.utc),
            *resolve_timezone("Asia/Karachi"),
        )
        self.assertEqual(plan.schedule.run_times_local, ["10:00", "13:00", "16:00"])
        self.assertEqual(plan.schedule.weekdays, [1, 2, 3, 4, 5])
        self.assertEqual(plan.schedule.first_run_at_utc, datetime(2026, 12, 7, 5, tzinfo=timezone.utc))

    def test_plan_skips_nonexistent_local_dst_slot(self):
        request = extracted(
            start_date_local=date(2027, 3, 14), end_date_local=date(2027, 3, 15),
            run_times_local=["02:30"], timezone="America/New_York",
        ).request
        plan = make_plan(
            request, proposal(), PlannerPolicy(), datetime(2027, 3, 13, tzinfo=timezone.utc),
            *resolve_timezone("America/New_York"),
        )
        self.assertEqual(plan.schedule.first_run_at_utc, datetime(2027, 3, 15, 6, 30, tzinfo=timezone.utc))

    def test_expired_window_and_nonpublic_url_trigger_clarification(self):
        now = datetime(2026, 11, 30, 16, tzinfo=timezone.utc)
        with self.assertRaisesRegex(ClarificationNeeded, "no remaining runs"):
            make_plan(
                extracted(end_date_local=date(2026, 11, 30), run_times_local=["09:00"]).request,
                proposal(), PlannerPolicy(), now, *resolve_timezone("UTC"),
            )
        with self.assertRaisesRegex(ClarificationNeeded, "public HTTP"):
            make_plan(
                extracted(requested_sources=["http://127.0.0.1"]).request,
                proposal(), PlannerPolicy(), now, *resolve_timezone("UTC"),
            )


if __name__ == "__main__":
    unittest.main()
