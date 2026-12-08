import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from langchain_openai import ChatOpenAI

from backend.coding import worker as coding_worker
from backend.coding.agent import OpenAICodingAdvisor
from backend.drafting.agent import OpenAIDraftingAdvisor
from backend.lead_agents import model as lead_model
from backend.planner import worker as planner_worker
from backend.planner.agent import OpenAIAdvisor
from backend.summary.agent import OpenAISummaryAdvisor


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.client = self.enterContext(httpx.Client(transport=httpx.MockTransport(self.respond)))

    def respond(self, request):
        self.assertEqual(request.url.path, "/v1/chat/completions")
        payload = json.loads(request.content)
        schema = payload["response_format"]["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertFalse(payload["store"])
        self.requests.append((payload["model"], payload.get("reasoning_effort")))
        responses = {
            "Adaptation": {"engine": "playwright", "profile": "default", "search_terms": [], "extraction_fields": []},
            "PlanProposal": {
                "question": "Which location?", "business_type": None, "locations": [], "sources": [],
                "start_date_local": None, "end_date_local": None, "runs_per_day": None,
                "run_times_local": [], "weekdays": [], "window_start_local": None, "window_end_local": None,
            },
            "SummaryDraft": {
                "summary": "The listing identifies a bookstore.", "match_status": "supported",
                "match_reason": "The business category matches.", "evidence_sequences": [1],
            },
            "DraftProposal": {"message": "Hello, may I ask about your wholesale books?", "evidence_sequences": [1]},
        }
        return httpx.Response(200, json={
            "id": "chatcmpl-fixture", "object": "chat.completion", "created": 0, "model": payload["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": json.dumps(responses[schema["name"]]),
            }}],
        })

    def chat(self, **options):
        return ChatOpenAI(http_client=self.client, **options)

    def test_coding_and_planning_workers_send_the_configured_models(self):
        inherited = {
            name: value for name, value in os.environ.items() if not name.startswith(("LEADGEN_", "OPENAI_"))
        }
        with TemporaryDirectory() as temporary, patch.dict(os.environ, inherited | {
            "OPENAI_API_KEY": "test-only", "LEADGEN_DB_PATH": os.path.join(temporary, "model-test.sqlite3"),
            "LEADGEN_WHATSAPP_TOKEN": "test-only", "LEADGEN_WHATSAPP_CHATS": "chat-1",
        }, clear=True), patch("sys.argv", ["worker", "--once"]), patch("backend.main.PROJECT_ROOT", Path(temporary)):
            for worker, advisor, service in (
                (coding_worker, OpenAICodingAdvisor, "CodingService"),
                (planner_worker, OpenAIAdvisor, "PlannerService"),
            ):
                with patch.object(worker, "ChatOpenAI", side_effect=self.chat) as factory, patch.object(worker, service):
                    worker.main()
                    advisor(self.chat(**factory.call_args.kwargs)).propose({})
        self.assertEqual(self.requests, [("gpt-6.1-terra", "medium"), ("gpt-6-sol", None)])

    def test_drafting_and_summary_switch_while_running_and_keep_explicit_overrides(self):
        with patch.object(lead_model, "ChatOpenAI", side_effect=self.chat), patch.object(lead_model, "datetime") as clock:
            chat = lead_model.LeadTextChat(None, api_key="test-only", timeout=5)
            summary = OpenAISummaryAdvisor(chat)
            drafting = OpenAIDraftingAdvisor(chat)
            clock.now.return_value = datetime(2026, 12, 10, 23, 59, tzinfo=timezone.utc)
            self.assertEqual(summary.summarize({}).evidence_sequences, [1])
            self.assertEqual(drafting.draft({}).evidence_sequences, [1])
            clock.now.return_value = datetime(2026, 12, 11, tzinfo=timezone.utc)
            self.assertEqual(summary.summarize({}).evidence_sequences, [1])
            self.assertEqual(drafting.draft({}).evidence_sequences, [1])
            manual = lead_model.LeadTextChat("gpt-6.1-terra", api_key="test-only", timeout=5)
            self.assertEqual(OpenAISummaryAdvisor(manual).summarize({}).evidence_sequences, [1])
        self.assertEqual(self.requests, [
            ("gpt-5-nano", "minimal"), ("gpt-5-nano", "minimal"),
            ("gpt-6-luna", "none"), ("gpt-6-luna", "none"), ("gpt-6.1-terra", None),
        ])
