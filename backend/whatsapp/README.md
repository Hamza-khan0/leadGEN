# WhatsApp module

This module accepts text requests, queues them for the parser, and queues packaged replies for delivery. It stores message IDs, chat routing, claim state, and delivery results in SQLite. The parser uses the durable inbox. The packager and delivery worker share the outbox. A loopback Node bridge connects both paths to the personal assistant's WhatsApp Web client.

## Run locally

Run these commands from the `leadGEN` project root in PowerShell with Python 3.11.5 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:create_app --factory --host 127.0.0.1 --port 8000
```

The API, workers, dashboard gateway, and standalone WhatsApp bridge read the project-root `.env`. Use `test-chat` for local simulations. Standalone WhatsApp pairing adds your self-chat to the allowlist. Send `Authorization: Bearer <token>` with every module request. The token authorizes trusted backend components. Keep it out of browser code.

| Setting | Purpose | Default |
| --- | --- | --- |
| `LEADGEN_WHATSAPP_TOKEN` | Internal bearer token | Required |
| `LEADGEN_WHATSAPP_CHATS` | Comma-separated allowlist of chat IDs | Required |
| `LEADGEN_DB_PATH` | SQLite file path | `.runtime/leadgen.sqlite3` under the project root |
| `LEADGEN_WHATSAPP_LEASE_SECONDS` | Time for a consumer to report a claim result | `120` |
| `LEADGEN_WHATSAPP_MAX_ATTEMPTS` | Attempts per message | `5` |

Startup applies `database/migrations/001_whatsapp.sql`. Keep the database and WhatsApp session files out of version control. OpenAPI is available at `/docs` on the local server.

## Routes and connections

All paths below are relative to `/api/whatsapp`. Queue operations return `202` with an accepted message, or `200` for a duplicate or ignored event. Status responses omit the body and claim token. Polling consumers receive `204` when the queue has no eligible items.

| Method and path | Caller | Purpose |
| --- | --- | --- |
| `POST /inbound` | WhatsApp connection | Save a new user text event |
| `GET /inbound/{message_id}` | Backend | Check parser handoff status |
| `POST /inbound/claim` | Parser consumer | Claim one request for processing |
| `POST /inbound/{message_id}/result` | Parser consumer | Record processing success, retry, or failure |
| `POST /outbound` | Packager, planner, or parser | Queue a lead, clarification, confirmation, or status message |
| `GET /outbound/{message_id}` | Backend | Check delivery status and any recorded receipt |
| `POST /output/{message_id}` | Trusted backend caller | Deliver one saved outbox message to the original chat |
| `POST /outbound/claim` | WhatsApp connection | Claim one message to send to its resolved chat |
| `POST /outbound/{message_id}/result` | WhatsApp connection | Record a send, retry, failure, or uncertain result |
| `POST /outbound/{message_id}/reconcile` | WhatsApp connection or operator | Resolve whether an uncertain message was sent |

### WhatsApp connection to inbox

Post the original text and stable chat and message IDs. The WhatsApp connection supplies the origin as `user`, `leadgen`, or `system`. Mark service-generated messages `leadgen` even in a self-chat. The module also filters a recorded outbound provider ID if it appears again in the same chat. Redelivery of the same inbound ID and text returns the original inbox record. Reusing an ID with changed content returns `409`.

```json
{
  "chat_id": "test-chat",
  "provider_message_id": "incoming-1",
  "origin": "user",
  "text": "Find coffee shops in Lahore. Run twice a day."
}
```

### Inbox to parser

Claim a message to receive `message` metadata, the original `text`, a `claim_token`, and `lease_expires_at`. Use `message.id` as the parser's idempotency key when saving the downstream request. Once that handoff is durable, report `processed` with the claim token. Report `retry` for a temporary failure or `failed` for a terminal one. An optional short `error_code` can describe the issue. Expired inbound claims become eligible for processing again within the attempt limit.

### Packager to outbox

Use the ID of the accepted inbox record as `inbound_id`. The module resolves the destination from that record, which keeps replies tied to the original chat. For lead delivery, use the canonical lead ID as the `idempotency_key` and keep the original request reference and text stable across retries. Keys are scoped to the destination chat and message kind. The campaign and lead modules own canonical identity and merge handling.

```json
{
  "inbound_id": "<message.id from inbound>",
  "idempotency_key": "lead-123",
  "kind": "lead",
  "text": "Coffee shop lead\nhttps://example.com/coffee"
}
```

### Outbox to WhatsApp Web

Use the package's `outbound_message_id` to call `POST /api/whatsapp/output/{message_id}` with the internal bearer token and an empty body. The route uses the saved chat and text. Its response is the current outbox status. `completed` includes the WhatsApp message ID, and repeat calls return that same receipt. If the bridge is offline, a queued send returns HTTP `503` with its delivery attempt count intact. An `uncertain` send stays on hold. The worker periodically checks saved bridge receipts, and calling the route again checks immediately. Once an operator verifies that the message is absent from the chat, `POST /outbound/{message_id}/reconcile` with `not_sent` can release it for retry.

The delivery worker automatically processes packaged leads and other queued replies. The worker and endpoint claim from the same queue. A call for one outbox ID only claims that message. Temporary failures confirmed to precede any send use exponential backoff starting at five seconds, capped at five minutes. An expired outbound claim moves to `uncertain`. Both queues persist across restarts, claims are atomic, and stale claim tokens receive HTTP `409`.

### Configure the WhatsApp Web bridge

Set these variables in the shells used to start the API, worker, and bridge.

| Setting | Purpose |
| --- | --- |
| `LEADGEN_WHATSAPP_TOKEN` | Internal API bearer token for the endpoint and other module routes |
| `LEADGEN_WHATSAPP_CHATS` | Comma-separated list of the exact WhatsApp chat IDs allowed to receive replies |
| `LEADGEN_WHATSAPP_BRIDGE_TOKEN` | Separate private bearer token shared by the API, worker, and local bridge |
| `LEADGEN_WHATSAPP_BRIDGE_URL` | Local bridge URL for the API and worker, typically `http://127.0.0.1:8790` |
| `LEADGEN_WHATSAPP_BRIDGE_PORT` | Bridge listen port, which defaults to `8790` |
| `LEADGEN_WHATSAPP_INBOUND_URL` | Set to `http://127.0.0.1:8000/api/whatsapp/inbound` to enable receiving. Use the API's actual local port. |
| `LEADGEN_WHATSAPP_SELF_CHAT` | Self-chat ID saved automatically during standalone pairing. |
| `LEADGEN_PERSONAL_ASSISTANT_DIR` | Optional directory containing the personal assistant's installed Node dependencies. Defaults to the adjacent `personal assistant` folder. |
| `LEADGEN_WHATSAPP_BROWSER_PATH` | Optional browser executable path for the standalone bridge |

For a standalone connection, pair LeadGEN once from the project root.

```powershell
node backend/whatsapp/bridge.mjs --pair
```

Open [the local pairing page](http://127.0.0.1:8791/) on the computer. On your phone, open WhatsApp, choose **Linked Devices → Link a Device**, and scan the QR code. LeadGEN saves the linked account's self-chat to `.env` when the page confirms the connection. Start or restart any API and worker processes so they pick up the new allowlist. If WhatsApp unlinks the device, repeat pairing.

The standalone process uses the same `whatsapp-web.js` library as the personal assistant and stores its login under `.runtime/whatsapp-bridge/auth`. Start the bridge after pairing. The bridge stores send receipts under `.runtime/whatsapp-bridge/receipts`. Keep both directories private and retain them across restarts. [WhatsApp Web Client](https://docs.wwebjs.dev/Client.html) · [LocalAuth](https://docs.wwebjs.dev/LocalAuth.html)

```powershell
node backend/whatsapp/bridge.mjs
```

For a shared process integration, import `startDeliveryBridge` from `backend/whatsapp/bridge.mjs` and call it with the personal assistant's initialized client and the authorized chat settings.

Start the delivery worker in another shell with the same SQLite path and bridge settings. Add `--once` to try one eligible message.

```powershell
.\.venv\Scripts\python.exe -m backend.whatsapp.worker
```

## Verify locally

Run the HTTP and SQLite tests from the project root. They use temporary databases and simulated chat events.

```powershell
.\.venv\Scripts\python.exe -m pip install httpx
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
```

The Node tests use a simulated WhatsApp client to check chat authorization and receipt recovery across bridge restarts.

```powershell
node --test backend/whatsapp/bridge.test.mjs
```

### Receive requests in WhatsApp

Start the API and bridge after pairing, then open **Message yourself** in WhatsApp.

End every request and clarification reply with a full stop (`.`). For example, send `Find bookshops in Lahore.` The bridge forwards the original text to the parser, including its punctuation. When a LeadGEN reply would end in a full stop, the bridge adds a separate `— LeadGEN` signature on delivery. Saved package text and message receipts keep their existing format. Reserve final full stops for your messages if another automation shares the same self-chat.

Other authorized direct chats can receive plain-text requests from the other participant. The bridge filters outgoing messages in those chats, as well as groups, media, and status events.

The bridge saves each accepted event under `.runtime/whatsapp-bridge/receipts/inbox` before calling the API. Temporary errors keep it on disk for retry. The backend deduplicates repeated events by WhatsApp message ID in the chat. Permanently rejected and malformed saved entries are kept in the `rejected` subdirectory for inspection while the remaining queue continues. The Node tests verify this path with a simulated client. The live connection still needs an authenticated WhatsApp session.
