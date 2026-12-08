import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient
from langchain_openai import ChatOpenAI

from backend.json_fit.contracts import ExtractedRequest, Extraction
from backend.json_fit.extractor import OpenAIExtractor, RetryExtraction
from backend.json_fit.service import JsonFitService
from backend.json_fit.store import MAX_CLARIFICATION_MESSAGES, JsonFitStore
from backend.main import WhatsAppSettings, create_app
from backend.whatsapp.store import MessageConflict


def extraction(**fields):
    values = {
        "business_type": "coffee shops",
        "locations": ["Lahore"],
        "requested_sources": ["https://example.com/shops"],
        "lead_criteria": ["public business email"],
        "runs_per_day": 2,
        "run_times_local": [],
        "timezone": None,
        "start_date_local": None,
        "end_date_local": None,
        "max_leads_per_run": None,
        "schedule_notes": ["until next Friday"],
        "additional_requirements": [],
        **fields,
    }
    return Extraction(
        disposition="request", request=ExtractedRequest.model_validate(values), question=None,
    )


class JsonFitTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.settings = WhatsAppSettings(
            api_token="test-only-token",
            allowed_chats=frozenset({"chat-1", "chat-2"}),
            db_path=Path(temporary.name) / "parser.sqlite3",
            lease_seconds=10,
        )
        self.client = self.enterContext(TestClient(create_app(self.settings)))
        self.client.headers["Authorization"] = "Bearer test-only-token"
        self.inbox = self.settings.make_store()
        self.extractor = Mock()
        self.results = JsonFitStore(self.settings.db_path, self.settings.allowed_chats)
        self.service = JsonFitService(self.inbox, self.results, self.extractor)

    def receive(self, provider_id, text, chat_id="chat-1"):
        response = self.client.post("/api/whatsapp/inbound", json={
            "chat_id": chat_id, "provider_message_id": provider_id, "origin": "user", "text": text,
        })
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["message"]["id"]

    def feed(self, **params):
        response = self.client.get("/api/json-fit/requests", params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_ready_request_flows_from_whatsapp_to_planner_feed(self):
        message = "Find coffee shops in Lahore using https://example.com/shops.\nRun twice a day until next Friday."
        inbound_id = self.receive("text-1", message)
        self.assertEqual(self.feed()["requests"], [])
        self.extractor.extract.return_value = extraction()
        self.assertTrue(self.service.process_next())
        self.assertFalse(self.service.process_next())
        self.extractor.extract.assert_called_once_with([message], None)
        self.assertEqual(self.inbox.get("inbound", inbound_id).status, "completed")

        batch = self.feed(limit=1)
        record = batch["requests"][0]
        self.assertEqual(record["inbound_id"], inbound_id)
        self.assertEqual(record["root_inbound_id"], inbound_id)
        self.assertEqual(record["request"]["schema_version"], 1)
        self.assertEqual(record["request"]["runs_per_day"], 2)
        self.assertEqual(record["request"]["requested_sources"], ["https://example.com/shops"])
        self.assertIsNone(record["request"]["timezone"])
        self.assertEqual(record["request"]["schedule_notes"], ["until next Friday"])
        self.assertEqual(self.feed(after=batch["next_cursor"])["requests"], [])
        self.assertEqual(self.client.get(f"/api/json-fit/requests/{inbound_id}").json(), record)
        self.assertEqual(
            self.client.get("/api/json-fit/requests", headers={"Authorization": "Bearer wrong"}).status_code,
            401,
        )

    def test_clarification_links_one_same_chat_answer_and_preserves_original_context(self):
        initial = "Find coffee shops in Lahore and run twice a day, at 9 AM only."
        inbound_id = self.receive("text-1", initial)
        self.extractor.extract.return_value = extraction(run_times_local=["09:00"])
        self.service.process_next()
        self.assertEqual(self.feed()["requests"], [])
        prompt = self.inbox.claim("outbound")
        self.assertEqual(prompt.message.chat_id, "chat-1")
        self.assertIn(f"FIT-{inbound_id}", prompt.text)

        unrelated = self.receive("wrong-chat", f"FIT-{inbound_id} Only at 9 AM", chat_id="chat-2")
        self.service.process_next()
        self.assertEqual(self.results.get(unrelated).status, "invalid_reference")
        self.assertEqual(self.extractor.extract.call_count, 1)

        followup = self.receive("text-2", f"FIT-{inbound_id} Only at 9 AM")
        self.extractor.extract.return_value = extraction(runs_per_day=1, run_times_local=["09:00"])
        self.service.process_next()
        self.extractor.extract.assert_called_with([initial, "Only at 9 AM"], self.results.get(inbound_id).user_message)
        ready = self.feed()["requests"][0]
        self.assertEqual(ready["inbound_id"], followup)
        self.assertEqual(ready["root_inbound_id"], inbound_id)
        self.assertEqual(ready["parent_inbound_id"], inbound_id)

        duplicate_reply = self.receive("text-3", f"FIT-{inbound_id} Twice at 9 AM and 3 PM")
        self.service.process_next()
        self.assertEqual(self.results.get(duplicate_reply).status, "invalid_reference")
        self.assertEqual(len(self.feed()["requests"]), 1)

    def test_long_clarification_requires_a_fresh_request_without_another_model_call(self):
        self.extractor.extract.return_value = Extraction(
            disposition="clarify", request=None, question="Which town?",
        )
        current = self.receive("context-0", "Find bookstores.")
        self.assertTrue(self.service.process_next())
        for index in range(1, MAX_CLARIFICATION_MESSAGES):
            current = self.receive(f"context-{index}", f"FIT-{current} I'm still deciding.")
            self.assertTrue(self.service.process_next())
            self.assertEqual(self.results.get(current).status, "needs_clarification")
        last = self.receive("context-overflow", f"FIT-{current} Lahore is fine.")
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.extractor.extract.call_count, MAX_CLARIFICATION_MESSAGES)
        response = self.results.get(last)
        self.assertEqual(response.status, "invalid_reference")
        self.assertIn("complete lead request", response.user_message)

    def test_temporary_extractor_failure_retries_without_publishing_a_result(self):
        inbound_id = self.receive("text-1", "Find coffee shops in Lahore.")
        self.extractor.extract.side_effect = [RetryExtraction("model_unavailable"), extraction()]
        starts = time.time()
        with patch("backend.whatsapp.store.time") as inbox_clock:
            inbox_clock.time.return_value = starts
            self.service.process_next()
            self.assertIsNone(self.results.get(inbound_id))
            self.assertEqual(self.inbox.get("inbound", inbound_id).error_code, "model_unavailable")
            self.assertFalse(self.service.process_next())
            inbox_clock.time.return_value = starts + 5
            self.assertTrue(self.service.process_next())
        self.assertEqual(self.inbox.get("inbound", inbound_id).attempts, 2)
        self.assertEqual(self.results.get(inbound_id).status, "ready")

    def test_failed_outbox_write_rolls_back_result_and_inbox_acknowledgment(self):
        inbound_id = self.receive("text-1", "Find coffee shops in one of these cities: Lahore or Karachi.")
        self.extractor.extract.return_value = Extraction(
            disposition="clarify", request=None, question="Should I use Lahore, Karachi, or both?",
        )
        starts = time.time()
        with patch("backend.whatsapp.store.time") as inbox_clock:
            inbox_clock.time.return_value = starts
            with patch.object(self.inbox, "_enqueue", side_effect=MessageConflict("failed outbox write")):
                self.service.process_next()
            self.assertIsNone(self.results.get(inbound_id))
            self.assertEqual(self.inbox.get("inbound", inbound_id).status, "processing")
            inbox_clock.time.return_value = starts + 11
            self.assertTrue(self.service.process_next())
            self.assertIsNotNone(self.inbox.claim("outbound"))
            self.assertIsNone(self.inbox.claim("outbound"))
        self.assertEqual(self.results.get(inbound_id).status, "needs_clarification")
        self.assertEqual(self.inbox.get("inbound", inbound_id).status, "completed")
        self.assertEqual(self.extractor.extract.call_count, 2)

    def test_irrelevant_messages_leave_no_planner_work_or_outbound_message(self):
        inbound_id = self.receive("text-1", "Thanks!")
        self.extractor.extract.return_value = Extraction(disposition="ignore", request=None, question=None)
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.results.get(inbound_id).status, "ignored")
        self.assertEqual(self.feed()["requests"], [])
        self.assertIsNone(self.inbox.claim("outbound"))


class OpenAIExtractorTest(unittest.TestCase):
    def test_emits_strict_schema_and_parses_structured_response(self):
        sample = extraction(
            run_times_local=["09:00", "15:30"],
            start_date_local="2026-12-01",
            end_date_local="2026-12-08",
        )
        captured = []

        def provider(request):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            payload = json.loads(request.content)
            captured.append(payload)
            return httpx.Response(200, json={
                "id": "chatcmpl-test", "object": "chat.completion", "created": 0, "model": "gpt-4.1-mini",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": sample.model_dump_json(),
                }}],
            })

        with httpx.Client(transport=httpx.MockTransport(provider)) as client:
            chat = ChatOpenAI(
                model="gpt-4.1-mini", api_key="test-only", http_client=client,
                max_retries=0, use_responses_api=False, store=False,
            )
            result = OpenAIExtractor(chat).extract(["Find cafés."], None)
        self.assertEqual(result, sample)
        payload = captured[0]
        self.assertFalse(payload["store"])
        self.assertTrue(payload["response_format"]["json_schema"]["strict"])
        self.assertEqual(payload["messages"][0]["role"], "system")
        self.assertEqual(json.loads(payload["messages"][1]["content"])["messages_in_order"], ["Find cafés."])


if __name__ == "__main__":
    unittest.main()
