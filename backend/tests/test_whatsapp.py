import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import WhatsAppSettings, create_app


class WhatsAppRoutesTest(unittest.TestCase):
    prefix = "/api/whatsapp"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.settings = WhatsAppSettings(
            api_token="test-only-token",
            allowed_chats=frozenset({"test-chat", "second-chat"}),
            db_path=Path(temporary.name) / "test.sqlite3",
            lease_seconds=10,
            max_attempts=2,
        )
        self.client = self.enterContext(TestClient(create_app(self.settings)))
        self.client.headers["Authorization"] = "Bearer test-only-token"

    def post(self, path, data=None, *, client=None):
        client = self.client if client is None else client
        return client.post(self.prefix + path, json=data)

    def inbound(self, **overrides):
        return self.post("/inbound", {
            "chat_id": "test-chat",
            "provider_message_id": "incoming-1",
            "origin": "user",
            "text": "Find coffee shops in Lahore.\nRun twice a day.",
            **overrides,
        })

    def queue_outbound(self, inbound_id, **overrides):
        return self.post("/outbound", {
            "inbound_id": inbound_id,
            "idempotency_key": "lead-123",
            "kind": "lead",
            "text": "Coffee shop lead\nhttps://example.com/coffee",
            **overrides,
        })

    def claim(self, direction, *, client=None):
        response = self.post(f"/{direction}/claim", client=client)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_request_to_same_chat_delivery_across_restart(self):
        inbound = self.inbound()
        self.assertEqual(inbound.status_code, 202)
        inbound_id = inbound.json()["message"]["id"]
        duplicate = self.inbound()
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.json()["disposition"], "duplicate")
        self.assertEqual(duplicate.json()["message"]["id"], inbound_id)

        with TestClient(create_app(self.settings)) as restarted:
            restarted.headers["Authorization"] = "Bearer test-only-token"
            request = self.claim("inbound", client=restarted)
            self.assertEqual(request["message"]["id"], inbound_id)
            self.assertIn("\nRun twice a day.", request["text"])
            acknowledgment = {"claim_token": request["claim_token"], "outcome": "processed"}
            for _ in range(2):
                reply = self.post(f"/inbound/{inbound_id}/result", acknowledgment, client=restarted)
                self.assertEqual(reply.status_code, 200)
                self.assertEqual(reply.json()["status"], "completed")
            self.assertEqual(self.post("/inbound/claim", client=restarted).status_code, 204)

        queued = self.queue_outbound(inbound_id)
        self.assertEqual(queued.status_code, 202)
        outbound_id = queued.json()["message"]["id"]
        self.assertEqual(self.queue_outbound(inbound_id).json()["disposition"], "duplicate")
        with TestClient(create_app(self.settings)) as restarted:
            restarted.headers["Authorization"] = "Bearer test-only-token"
            delivery = self.claim("outbound", client=restarted)
        self.assertEqual(delivery["message"]["chat_id"], "test-chat")
        self.assertEqual(delivery["message"]["inbound_id"], inbound_id)
        self.assertIn("https://example.com/coffee", delivery["text"])
        invalid_receipt = self.post(f"/outbound/{outbound_id}/result", {
            "claim_token": delivery["claim_token"], "outcome": "retry",
            "provider_message_id": "unconfirmed-1",
        })
        self.assertEqual(invalid_receipt.status_code, 422)
        result = self.post(f"/outbound/{outbound_id}/result", {
            "claim_token": delivery["claim_token"], "outcome": "sent",
            "provider_message_id": "sent-1",
        })
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["status"], "completed")
        status = self.client.get(self.prefix + f"/outbound/{outbound_id}").json()
        self.assertEqual(status["provider_message_id"], "sent-1")
        self.assertNotIn("text", status)

        echo = self.inbound(provider_message_id="sent-1")
        self.assertEqual(echo.json()["disposition"], "ignored")
        self.assertEqual(self.post("/inbound/claim").status_code, 204)

    def test_auth_validation_and_idempotency_conflicts(self):
        bad_auth = self.client.post(self.prefix + "/inbound/claim", headers={"Authorization": "Bearer bad"})
        self.assertEqual(bad_auth.status_code, 401)
        self.assertEqual(self.inbound(chat_id="unlisted").status_code, 403)
        self.assertEqual(self.inbound(text=" \n ").status_code, 422)
        self.assertEqual(self.inbound(origin="leadgen").json()["disposition"], "ignored")
        self.assertEqual(self.inbound(origin="system").json()["disposition"], "ignored")
        self.assertEqual(self.queue_outbound("missing").status_code, 404)
        inbound_id = self.inbound().json()["message"]["id"]
        self.assertEqual(self.inbound(text="Changed request").status_code, 409)
        self.assertEqual(self.inbound(chat_id="second-chat").status_code, 202)
        self.assertEqual(self.queue_outbound(inbound_id, chat_id="second-chat").status_code, 422)
        self.assertEqual(self.queue_outbound(inbound_id).status_code, 202)
        self.assertEqual(self.queue_outbound(inbound_id, text="Changed text").status_code, 409)

    def test_outbound_lease_expiry_holds_send_until_reconciled(self):
        with patch("backend.whatsapp.store.time") as clock:
            clock.time.return_value = 1_800_000_000
            inbound_id = self.inbound().json()["message"]["id"]
            outbound_id = self.queue_outbound(inbound_id).json()["message"]["id"]
            old_claim = self.claim("outbound")

            clock.time.return_value += 11
            scoped = replace(self.settings, allowed_chats=frozenset({"second-chat"})).make_store()
            self.assertIsNone(scoped.reserve_receipt_check())
            self.assertEqual(self.settings.make_store().get("outbound", outbound_id).status, "processing")
            self.assertEqual(self.post("/outbound/claim").status_code, 204)
            status = self.client.get(self.prefix + f"/outbound/{outbound_id}").json()
            self.assertEqual(status["status"], "uncertain")
            self.assertEqual(self.post(f"/outbound/{outbound_id}/result", {
                "claim_token": old_claim["claim_token"], "outcome": "sent",
            }).status_code, 409)

            response = self.post(f"/outbound/{outbound_id}/reconcile", {"outcome": "not_sent"})
            self.assertEqual(response.json()["status"], "queued")
            self.assertEqual(self.post("/outbound/claim").status_code, 204)
            clock.time.return_value += 5
            current = self.claim("outbound")
            self.assertEqual(current["message"]["attempts"], 2)
            self.assertNotEqual(current["claim_token"], old_claim["claim_token"])
            response = self.post(f"/outbound/{outbound_id}/result", {
                "claim_token": current["claim_token"], "outcome": "retry", "error_code": "offline",
            })
            self.assertEqual(response.json()["status"], "failed")

    def test_inbound_lease_expiry_reclaims_same_id(self):
        with patch("backend.whatsapp.store.time") as clock:
            clock.time.return_value = 1_800_000_000
            inbound_id = self.inbound().json()["message"]["id"]
            old_claim = self.claim("inbound")
            clock.time.return_value += 11
            new_claim = self.claim("inbound")
            self.assertEqual(new_claim["message"]["id"], inbound_id)
            self.assertEqual(new_claim["message"]["attempts"], 2)
            self.assertEqual(self.post(f"/inbound/{inbound_id}/result", {
                "claim_token": old_claim["claim_token"], "outcome": "processed",
            }).status_code, 409)

    def test_concurrent_workers_cannot_both_claim_same_message(self):
        self.inbound()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.post("/inbound/claim").status_code, range(2)))
        self.assertEqual(sorted(results), [200, 204])


if __name__ == "__main__":
    unittest.main()
