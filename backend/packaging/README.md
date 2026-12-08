# Packaging module

The packager combines a canonical lead, its source links, and whichever agent outputs are available into one message. It saves the exact text in SQLite and enqueues it for the WhatsApp chat that started the campaign. The existing WhatsApp delivery worker owns sending and receipts.

## Connections

1. The worker consumes committed scraper observations, assigns chat-scoped canonical IDs, and persists forwarding records. It submits the campaign ID, canonical lead ID, saved lead snapshot, and observation sequence IDs to the packager. Trusted callers can also supply optional drafting context such as sender name, business, purpose, tone, and language.
2. In one transaction, the packager resolves the originating chat, attaches or creates both agent jobs, and saves the package. Each agent snapshots its own chat toggle. Existing jobs can be attached when their campaign, lead snapshot, and observations match. When attaching an existing drafting job, an omitted drafting context reuses that job's context.
3. The packager waits until both agent statuses are `ready`, `skipped`, or `failed`. When both jobs are already terminal, it can assemble the message during submission. The packager worker handles jobs that finish later.
4. A second transaction saves the final payload and enqueues one WhatsApp message using the canonical lead ID as the idempotency key. The job stores the outbox message ID and exposes its current delivery status and receipt.

A repeated submission for the same chat and canonical lead returns the original package. The first snapshot is fixed for that delivery. An incompatible preexisting agent job returns HTTP `409` with no partial package or new agent job. When a different message already occupies the same WhatsApp outbox key, the package is `blocked` with `outbox_message_conflict` and retains its assembled text for inspection.

## Message content

Every package includes the lead name, available public contact details, and saved source links. The two agent sections follow the chat's saved choices.

| Summary | Drafting | Included agent sections |
| --- | --- | --- |
| On | On | Summary with campaign fit, and draft marked for review |
| On | Off | Summary with campaign fit |
| Off | On | Draft marked for review |
| Off | Off | Lead details and sources only |

When an enabled agent fails after retrying, the package includes the available sections and identifies the unavailable section. Disabled sections are omitted. Source URLs cited by an agent appear first, repeated links appear once, and the payload uses a 6,000-character internal budget. The source list keeps whole links and shows a count when it omits additional links.

## API

The three operations use the shared internal bearer token and are scoped to configured chats.

| Operation | Purpose |
| --- | --- |
| `POST /api/packaging/jobs` | Submit a lead and start packaging. Returns `202` for a new job or `200` for a duplicate. |
| `GET /api/packaging/jobs?after=0&limit=25` | List packages in submission order. Optionally filter by `chat_id`. |
| `GET /api/packaging/jobs/{job_id}` | Read the package, agent statuses, saved text, outbox ID, and current delivery status. |

A job submission looks like this.

```json
{
  "campaign_id": "<saved campaign ID>",
  "lead_id": "lead-123",
  "lead": {"name": "Market Road Bookshop", "location": "Lahore"},
  "observation_sequences": [42],
  "drafting_context": {"tone": "friendly", "purpose": "Discuss wholesale orders"}
}
```

`waiting` means an agent job is still pending. `packaged` means the text and its outbox entry are committed. The separate `outbound_status` field reports WhatsApp delivery progress. SQLite stores the links in `packaging_jobs`, including both agent job IDs and the outbox message ID. The delivery worker processes queued output automatically when configured. To dispatch one package, pass its `outbound_message_id` to `POST /api/whatsapp/output/{message_id}`. [WhatsApp delivery setup](../whatsapp/README.md#outbox-to-whatsapp-web)

## Run locally

Use the same SQLite and WhatsApp backend settings as the API and agent workers. Start the packager from the project root.

```powershell
.\.venv\Scripts\python.exe -m backend.packaging.worker
```

Pass `--once` to ingest one batch per authorized chat, submit at most one pending canonical lead, and complete at most one ready package. The worker needs no OpenAI credentials. The summary and drafting workers process their own queues. The shared schema includes `database/migrations/011_packaging.sql` and `database/migrations/012_canonical_leads.sql`.

Run `python -m unittest discover -s backend/tests -v` to verify package assembly, all four toggle combinations, retry behavior, and the same-chat outbox handoff.
