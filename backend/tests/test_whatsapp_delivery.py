import json
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from fastapi.testclient import TestClient

from backend.main import create_app
from backend.tests import test_packaging


class WhatsAppDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_packaging.PackagingTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.toggle("summary", False)
        self.fixture.toggle("drafting", False)
        self.calls = []
        self.receipts = {}
        self.connected = True
        self.lose_reply = False
        case = self

        class LocalBridge(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def send(self, status, value):
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.assert_access()
                if self.path == "/health":
                    self.send(200 if case.connected else 503, {"ready": case.connected})
                else:
                    receipt = case.receipts.get(self.path.split("/")[-1])
                    self.send(200 if receipt else 404, receipt or {"receipt": None})

            def do_POST(self):
                self.assert_access()
                assert self.path == "/send"
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                case.calls.append(data)
                reply = {"outcome": "sent", "provider_message_id": "fixture-" + data["message_id"]}
                case.receipts[data["message_id"]] = {"chat_id": data["chat_id"], **reply}
                self.send(200, {"bad": True} if case.lose_reply else reply)

            def assert_access(self):
                assert self.headers["Authorization"] == "Bearer fixture-bridge-key"

        server = ThreadingHTTPServer(("127.0.0.1", 0), LocalBridge)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        settings = replace(
            self.fixture.settings,
            whatsapp_bridge_url=f"http://127.0.0.1:{server.server_port}",
            whatsapp_bridge_token="fixture-bridge-key",
        )
        self.delivery = settings.make_whatsapp_delivery(settings.make_store())
        self.client = self.enterContext(TestClient(create_app(settings)))
        self.client.headers["Authorization"] = "Bearer test-token"

    def package(self, lead_id="lead-1"):
        response = self.fixture.submit(lead_id)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["job"]

    def test_only_targeted_package_is_sent_to_its_original_chat_and_is_idempotent(self):
        other = self.package("earlier")
        job = self.package()
        message_id = job["outbound_message_id"]
        url = f"/api/whatsapp/output/{message_id}"
        for _ in range(2):
            response = self.client.post(url)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "completed")
        sent, = self.calls
        self.assertEqual(sent["message_id"], message_id)
        self.assertEqual(sent["chat_id"], job["chat_id"])
        self.assertEqual(sent["text"], job["payload"])
        self.assertEqual(self.fixture.whatsapp.get("outbound", other["outbound_message_id"]).status, "queued")
        row = self.client.get(f"/api/packaging/jobs/{job['id']}").json()
        self.assertEqual(row["provider_message_id"], "fixture-" + message_id)

    def test_missing_or_disconnected_bridge_preserves_the_queue_without_using_an_attempt(self):
        job = self.package()
        message = job["outbound_message_id"]
        path = f"/api/whatsapp/output/{message}"
        self.assertEqual(self.fixture.client.post(path).status_code, 503)
        self.connected = False
        self.assertEqual(self.client.post(path).status_code, 503)
        pending = self.client.get(f"/api/whatsapp/outbound/{message}").json()
        self.assertEqual(pending["status"], "queued")
        self.assertEqual(pending["attempts"], 0)
        self.assertEqual(self.calls, [])

    def test_lost_reply_is_reconciled_using_the_saved_bridge_receipt_without_a_resend(self):
        message = self.package()["outbound_message_id"]
        url = f"/api/whatsapp/output/{message}"
        self.lose_reply = True
        uncertain = self.client.post(url).json()
        self.assertEqual(uncertain["status"], "uncertain")
        self.assertEqual(uncertain["error_code"], "bridge_response_uncertain")
        self.assertEqual(self.client.post("/api/whatsapp/outbound/claim").status_code, 204)
        self.connected = False
        self.assertTrue(self.delivery.process_next())
        completed = self.client.post(url).json()
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["provider_message_id"], "fixture-" + message)
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
