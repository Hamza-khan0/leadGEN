import os
import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.api_limits import MAX_API_BODY
from backend.main import WhatsAppSettings, create_app
from backend.storage import initialize_database, sqlite_connection


class InternalRouteTest(unittest.TestCase):
    def test_project_env_loads_defaults_without_overriding_the_process(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".env").write_text(
                "LEADGEN_WHATSAPP_TOKEN=fixture-token\nLEADGEN_WHATSAPP_CHATS=test-chat\n"
                "OPENAI_API_KEY=fixture-key\n", encoding="utf-8",
            )
            with patch("backend.main.PROJECT_ROOT", root), patch.dict(os.environ, {
                "LEADGEN_WHATSAPP_CHATS": "explicit-chat",
            }, clear=True):
                settings = WhatsAppSettings.from_environment()
                self.assertEqual(settings.api_token, "fixture-token")
                self.assertEqual(settings.allowed_chats, frozenset({"explicit-chat"}))
                self.assertNotIn("OPENAI_API_KEY", os.environ)
                WhatsAppSettings.from_environment(include_openai=True)
                self.assertEqual(os.environ["OPENAI_API_KEY"], "fixture-key")

    def test_worker_and_api_initializers_can_start_on_an_empty_database_together(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "simultaneous.sqlite3"
            start = Barrier(5)

            def initialize(_):
                start.wait(timeout=5)
                initialize_database(path)

            with ThreadPoolExecutor(max_workers=5) as pool:
                list(pool.map(initialize, range(5)))
            with sqlite_connection(path) as connection:
                self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())

    def test_api_limits_fixed_and_streamed_request_bodies(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = WhatsAppSettings(
                api_token="auth-test", allowed_chats=frozenset({"chat-1"}),
                db_path=Path(temp) / "body-limit.sqlite3",
            )
            with TestClient(create_app(settings), headers={"Authorization": "Bearer auth-test"}) as client:
                path = "/api/whatsapp/inbound"
                media = {"Content-Type": "application/json"}
                payload = b"x" * (MAX_API_BODY + 1)
                self.assertEqual(client.post(path, headers=media, content=payload).status_code, 413)
                streamed = client.post(path, headers=media, content=iter([payload[:128], payload[128:]]))
                self.assertEqual(streamed.status_code, 413, streamed.text)
                accepted = client.post(path, json={
                    "chat_id": "chat-1", "origin": "user", "provider_message_id": "fixture",
                    "text": "Find bookstores",
                })
                self.assertEqual(accepted.status_code, 202, accepted.text)

    def test_all_module_routes_are_mounted_and_require_the_internal_token(self):
        expected = {
            "whatsapp": {
                ("post", "/inbound"), ("get", "/inbound/{message_id}"),
                ("post", "/inbound/claim"), ("post", "/inbound/{message_id}/result"),
                ("post", "/outbound"), ("get", "/outbound/{message_id}"),
                ("post", "/outbound/claim"), ("post", "/outbound/{message_id}/result"),
                ("post", "/outbound/{message_id}/reconcile"), ("post", "/output/{message_id}"),
            },
            "json-fit": {("get", "/requests"), ("get", "/requests/{inbound_id}")},
            "planner": {
                ("get", "/requests/{inbound_id}"), ("get", "/campaigns"),
                ("get", "/campaigns/{campaign_id}"), ("get", "/handoffs/{consumer}"),
                ("put", "/handoffs/{consumer}/{campaign_id}"),
            },
            "scheduler": {
                ("get", "/campaigns/{campaign_id}"), ("get", "/runs"), ("get", "/runs/{run_id}"),
                ("post", "/runs/claim"), ("post", "/runs/{run_id}/heartbeat"),
                ("post", "/runs/{run_id}/result"),
            },
            "leads": {("get", ""), ("get", "/{lead_id}")},
            "campaigns": {("get", ""), ("get", "/{campaign_id}"), ("get", "/{campaign_id}/runs")},
            "settings": {("get", ""), ("patch", "")},
            "dashboard": {("get", "/stats")},
            "packaging": {("post", "/jobs"), ("get", "/jobs"), ("get", "/jobs/{job_id}")},
            "drafting": {
                ("post", "/jobs"), ("get", "/jobs/{job_id}"), ("get", "/results"),
                ("get", "/settings/{chat_id}"), ("patch", "/settings/{chat_id}"),
            },
            "summary": {
                ("post", "/jobs"), ("get", "/jobs/{job_id}"), ("get", "/results"),
                ("get", "/settings/{chat_id}"), ("patch", "/settings/{chat_id}"),
            },
            "scraper": {("get", "/observations"), ("get", "/runs/{run_id}/sources")},
            "coding": {
                ("get", "/templates"), ("get", "/campaigns/{campaign_id}"),
                ("post", "/campaigns/{campaign_id}/retry"), ("get", "/artifacts/{reference}"),
            },
        }
        expected_routes = {
            (method, f"/api/{module}{suffix}")
            for module, routes in expected.items()
            for method, suffix in routes
        }

        with tempfile.TemporaryDirectory() as temp:
            settings = WhatsAppSettings(
                api_token="auth-test", allowed_chats=frozenset({"chat-1"}),
                db_path=Path(temp) / "routes.sqlite3",
            )
            with TestClient(create_app(settings)) as client:
                paths = client.get("/openapi.json").json()["paths"]
                self.assertEqual({(method, path) for path, methods in paths.items() for method in methods}, expected_routes)
                for method, path in sorted(expected_routes):
                    with self.subTest(method=method, path=path):
                        self.assertIn({"HTTPBearer": []}, paths[path][method]["security"])
                        url = re.sub(r"\{[^}]+\}", "scheduler", path)
                        response = client.request(method, url, json={})
                        self.assertEqual(response.status_code, 401, response.text)


if __name__ == "__main__":
    unittest.main()
