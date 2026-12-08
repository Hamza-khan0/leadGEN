# leadGEN workflow and design

leadGEN turns a request in WhatsApp into a scheduled lead collection campaign. It stores the results in SQLite, optionally summarizes each new lead and drafts a reply, then sends one message per new lead back to the WhatsApp chat that submitted the request. The local React dashboard provides canonical leads, campaign and run status, WhatsApp delivery history, and both agent settings.

## 1. Technology and project layout

| Component | Design |
| --- | --- |
| WhatsApp | Reuse the personal assistant's WhatsApp Web client through a local Node bridge and Python delivery adapter. |
| Backend and API | Python and FastAPI |
| Request parser and packager | Python modules with validated input and output schemas |
| Agents | LangChain over the OpenAI API. Coding uses `gpt-6.1-terra` at medium reasoning. Planning uses `gpt-6-sol`. Drafting and summaries use `gpt-5-nano` until its December 11, 2026 shutdown and switch to `gpt-6-luna` that day. |
| Agent orchestration | LangGraph coordinates planning, scraper preparation, summarization, and drafting |
| Scheduling | APScheduler triggers due scraper runs using persisted campaign schedules |
| Collection | User-provided Python Playwright and Selenium templates, adapted per campaign |
| Storage | SQLite with versioned migrations |
| Dashboard | React and TypeScript using the FastAPI API |

- `backend/` contains the WhatsApp adapter, parser, agents and graphs, scheduler, scraper validation and execution, delivery worker, and API.
- `frontend/` contains the React dashboard and its loopback gateway.
- `database/` contains schema migrations and database maintenance scripts. Local database files, credentials, session data, and generated scraper copies belong in ignored runtime storage.

SQLite holds the durable campaign, run, lead, and delivery state. LangGraph coordinates agent steps. APScheduler supplies timing. Python services own persistence, scraping, and outbound messaging so those side effects are tracked independently of agent calls.

## 2. End-to-end workflow

```mermaid
flowchart TD
    WA["WhatsApp chat"] --> Intake["WhatsApp adapter"]
    Intake --> Parser["Python parser and JSON validation"]
    Parser --> Planner["Planner agent"]
    Planner --> Schedule["Persist schedule"]
    Planner --> Code["Coding agent adapts a template copy"]
    Code --> Check["Validate campaign scraper"]
    Check --> Ready["Activate ready campaign"]
    Schedule --> Ready
    Ready --> APS["APScheduler"]
    APS --> Scraper["Run campaign scraper"]
    Scraper --> DB["SQLite with insert-time deduplication"]
    DB --> Merge["Merge pass after every 50 committed entries"]
    Merge --> DB
    DB --> Outbox["Queue new lead for forwarding"]
    Outbox --> Summary["Summary agent, if enabled"]
    Outbox --> Draft["Drafting agent, if enabled"]
    Outbox --> Package["Python packager"]
    Summary --> Package
    Draft --> Package
    Package --> Delivery["WhatsApp delivery worker"]
    Delivery --> WA
    DB <--> API["FastAPI"]
    API <--> Dashboard["React dashboard"]
```

1. The user describes the leads they want in the authorized WhatsApp chat. The adapter records the inbound message and its chat ID. A stable message ID prevents redelivery from creating a second campaign. In the shared-number WhatsApp self-chat, the user ends requests and clarification replies with a full stop. The bridge keeps that ending reserved for the user by signing LeadGEN replies that would otherwise end in a full stop.
2. The Python parser turns the message into validated JSON. It extracts the user's stated requirements, preserves the original request, and marks missing fields for the planner. Invalid or contradictory instructions return a focused follow-up in the same chat.
3. The planner fills material gaps, resolves the schedule, and records which parts came from the user and which it inferred. A single orchestration step persists the proposed schedule and starts scraper preparation. The user receives a short WhatsApp confirmation with sources, frequency, time zone, and end date.
4. The coding agent chooses one of the supplied templates and modifies a temporary campaign copy. The backend validates it and retains the validated version for scheduled runs. Once the campaign has both a valid plan and a validated scraper, APScheduler can trigger it.
5. Each run executes the validated scraper, checks its output, and saves accepted records to SQLite. Exact matches are reconciled at insert time. Every 50 committed entries trigger the deeper deduplication pass.
6. The packaging worker reads committed observations and forwards each new canonical lead. The enabled LangGraph summary and drafting agents can process their jobs independently. The Python packager waits for both results, assembles one message per lead, and saves it in the outbox. The WhatsApp delivery worker sends it to the originating chat.
7. The dashboard API provides the canonical database, campaign status, run results, and both agent settings.

The WhatsApp transport contracts, local setup, and route reference are documented in the [WhatsApp module README](backend/whatsapp/README.md).

The backend exposes 50 internal routes. All 50 use the shared bearer token.

| Prefix | Connection | Routes |
| --- | --- | --- |
| /api/whatsapp | Chat events, delivery queue, same-chat output, and delivery receipts | 10 |
| /api/json-fit | Validated requests and clarification relations | 2 |
| /api/planner | Campaign plans and preparation handoffs | 5 |
| /api/scheduler | Schedule status, due runs, and execution reports | 6 |
| /api/coding | Template status, preparation jobs, and validated artifacts | 4 |
| /api/scraper | Source outcomes and the ordered observation feed | 2 |
| /api/summary | Summary jobs, completion feed, and the chat toggle | 5 |
| /api/drafting | Drafting jobs, completion feed, and the independent chat toggle | 5 |
| /api/packaging | Canonical lead intake, combined payloads, and outbox state | 3 |
| /api/leads | Canonical lead listing, observation evidence, and package details | 2 |
| /api/campaigns | Campaigns, schedules, and run results | 3 |
| /api/dashboard | Authorized workspace totals | 1 |
| /api/settings | Both agent settings for one authorized chat | 2 |

The FastAPI app and all nine workers initialize the same SQLite schema. A ready handoff must reference a saved schedule or validated script for the same campaign and plan version. An existing queued run whose artifact is unavailable stays in history as skipped. When the scraper worker claims a run, the scheduler returns its validated artifact reference and exact campaign plan.

## 3. Request, planning, and schedule contracts

The [JSON FIT module README](backend/json_fit/README.md) documents the parser worker, planner feed, and clarification links. The worker commits the parse result, any clarification reply, and the inbox acknowledgment together.

The parser retains the original text separately. Its structured output uses null for an unspecified scalar and an empty list where the user supplied no items. The example below shows a request with an unspecified schedule window.

```json
{
  "schema_version": 1,
  "business_type": "commercial cleaning companies",
  "locations": ["Lahore"],
  "requested_sources": [],
  "lead_criteria": ["public business email or contact page"],
  "runs_per_day": 2,
  "run_times_local": [],
  "timezone": null,
  "start_date_local": null,
  "end_date_local": null,
  "max_leads_per_run": null,
  "schedule_notes": [],
  "additional_requirements": []
}
```

The planner produces a separate validated plan. It includes campaign ID, business and location criteria, selected source URLs or approved source identifiers, the reason for each inferred source, local run times, an explicit time zone, the start and inclusive end dates, a lead cap, and the assumptions made. Store the request, plan, and plan version together so a run can be traced to the plan that created it.

- Explicit user instructions take precedence. A list of named sites is treated as the source scope unless the message invites additional sources. If no sites are supplied, the planner can select suitable public sources within operational limits.
- If the user gives the frequency without times, the planner spaces runs across a configured local collection window. With neither frequency nor duration specified, the initial defaults are one run per day for seven local calendar days. The default time zone comes from configuration. A date-only end date includes that local day.
- The planner should ask a follow-up when the request leaves materially different targets open, such as a location name that identifies multiple places. Link the answer to the pending request in the same chat and assemble a single plan.
- Validate URLs, frequency, date order, and caps before scheduling. Convert due instants to UTC for storage and display them in the campaign time zone. Run and lead caps are configurable and recorded in the plan.
- Persist the schedule in SQLite and restore active APScheduler jobs on startup. Use a stable job identity and a database uniqueness constraint on campaign plus scheduled time to prevent duplicate executions. Allow one active run per campaign. Coalesce missed intervals into at most one in-window run after downtime and record what happened.
- Use campaign states that distinguish awaiting clarification, preparing, active, failed, and completed. Track each run separately as queued, running, succeeded, partially succeeded, failed, or skipped. Stop scheduling after the end date. A run with zero matches is a successful run with a zero count.

The [planner module README](backend/planner/README.md) documents the worker, campaign and clarification relations, and the scheduler and coding handoff routes. Plans and both handoffs persist in SQLite. The scheduler can activate only after both handoffs are ready.

The [APScheduler module README](backend/scheduler/README.md) documents schedule staging, timer recovery, and the run queue API. A due job queues its campaign plan version and validated scraper reference for the scraper worker.

## 4. Scraper preparation and execution

The [coding agent README](backend/coding/README.md) describes how to register Playwright and Selenium templates. The agent selects an engine and supported profile, then inserts structured configuration into a temporary campaign copy. The plan fixes source scope and the lead cap. The validated script and its template revision are saved in SQLite, and temporary validation files are cleaned up.

The scraper must produce structured observations with a source URL, source record ID when available, observation time, company or lead name, location, website and public business contact fields where present, and source evidence relevant to the request. Missing fields are nullable. The backend assigns internal IDs and validates and bounds all output before storing it.

Before publishing a scraper artifact, compile and import the copy, then run a time-limited offline fixture and validate its output against the schema and source scope. A failed validation records a visible reason and blocks the coding handoff.

Run registered scraper copies in a subprocess with a fresh working directory, time and output limits, and a minimal environment. Browser requests follow the active source policy. The subprocess uses the worker account's filesystem permissions, so template registration requires trusted Python code. Keep OpenAI credentials, the WhatsApp session, and direct database access in the owning services. Apply per-source request limits and respect applicable public access rules. If a source blocks access or requires unavailable credentials, record the failure and continue with available planned sources where possible. Treat page text and extracted records as untrusted data throughout collection and agent processing.

The [scraper worker README](backend/scraper/README.md) documents the adapted browser templates, browser setup, source policy, and observation feed. The worker consumes a scheduled claim and commits accepted observations, source outcomes, and the run result together. Within-run repeats produce one observation. The packaging worker reads the same committed observations in sequence and tracks its own chat-scoped cursor.

## 5. Storage and deduplication

| Record | Purpose and key fields |
| --- | --- |
| Inbound messages | Unique provider message ID, chat ID, original text, arrival time, and any related request |
| Campaigns and plans | Validated request, plan version, originating chat, schedule, time zone, lifecycle state, and next run |
| Scraper revisions | Campaign and plan IDs, template engine and revision, validated artifact reference, and validation result |
| Scraper runs | Campaign and revision IDs, scheduled time, status, timestamps, source results, counts, and error details |
| Source observations | Original extracted fields and provenance, source identity, run ID, observation time, and canonical lead ID |
| Canonical leads | Current normalized identity and fields, first and last seen times, and merged source history |
| Campaign leads | Which campaigns found each canonical lead and when |
| Deduplication state | Durable committed-entry count or cursor and merge history with surviving lead IDs |
| Settings | Independent summary and drafting flags for the authorized chat or dashboard profile |
| Forwarding and delivery | Chat and canonical lead IDs, enabled-agent snapshot, packaging state, send attempts, and outgoing message reference when available |

The worker links an observation using the source record ID scoped to its seed URL, normalized business name and location, or business name and a matching contact when location is absent. The observation link, forwarding record, and cursor commit together. Run replays cannot advance the cursor or create another forward for the same observation.

After every 50 newly linked observations in a chat, the worker reviews business names with common legal suffixes removed. A review match requires the same normalized location and a matching website, business email, or phone. The merge keeps the original observations, fills missing fields using the other record, and maps old IDs to the surviving lead. It preserves the delivery with the strongest evidence of a send and suppresses extra queued messages. Sends already in progress or completed retain their history and receipts.

Use the originating chat and canonical lead ID as the delivery identity. If the same chat discovers the same lead in another campaign or run, record that association without queuing another lead message. Another authorized chat can receive its own delivery for that lead.

## 6. Agent processing and WhatsApp delivery

The [packaging module README](backend/packaging/README.md) describes canonical lead intake and combined delivery. The packager starts or attaches both agent jobs, saves one payload with the outbox entry, and exposes the original chat and delivery result. The WhatsApp worker drains the outbox through the local bridge. A trusted caller can also pass the package's `outbound_message_id` to `POST /api/whatsapp/output/{message_id}` to dispatch that entry and read its current status.

The [drafting agent README](backend/drafting/README.md) documents reviewable first-contact drafts, optional sender context, and a completion feed independent from summaries. The packager can match both results by chat and canonical lead ID.

The [summary agent README](backend/summary/README.md) defines the job submission, chat toggle, and completion feed for the packager. Summary jobs link a canonical lead ID to stored observations and the originating campaign. Skipped and failed results carry the lead snapshot for raw delivery.

| Agent | Input and output |
| --- | --- |
| Planner | Takes the validated request and configured defaults. Returns a structured plan, assumptions, or a targeted clarification. |
| Coding agent | Takes the plan, a supplied scraper template, and the output schema. Returns an adapted campaign copy for validation. |
| Summary agent | Takes the normalized lead, source evidence, and campaign criteria. Returns a short factual summary and why the lead matches. |
| Drafting agent | Takes the lead, source evidence, and user context needed for the request. Returns a short draft for the user to review. |

Keep source evidence with the lead and use it to ground summaries and drafts. Save the generated outputs along with processing status so retries can resume at the failed step. Agent-generated drafts are returned to the user for review.

At the start of forwarding, snapshot the two settings for that delivery. A setting change applies to leads that have yet to start processing. The packager always includes the essential lead fields and source links. The enabled agents determine what else appears.

| Summary | Drafting | WhatsApp message |
| --- | --- | --- |
| On | On | Lead details, summary, and draft |
| On | Off | Lead details and summary |
| Off | On | Lead details and draft |
| Off | Off | Raw lead details |

Persist the assembled payload before sending it. Retry transient failures using bounded backoff, with the same delivery record. If an agent repeatedly fails, deliver the lead with any available output and indicate which section was unavailable. If WhatsApp disconnects, keep unsent deliveries queued. If a send's outcome is uncertain, use a saved bridge receipt or independently verified message history to resolve it. Keep unresolved sends on hold and visible in delivery status. All lead messages go to the originating WhatsApp chat.

## 7. Dashboard and backend API

The dashboard and its API expose a searchable, paginated canonical lead list with campaign, source URL, and date filters. Lead detail returns linked evidence and the delivery package, including agent job IDs and the outbox receipt. Campaign data includes schedule status, the next run, and a feed of run outcomes and counts. Both agent settings are scoped to a chat.

FastAPI owns database access and returns scoped data for the authorized user. Bind the dashboard and API locally by default. Require an authenticated user session with campaign and chat scoping if they are exposed beyond the local machine. The dashboard gateway listens on loopback, checks browser sessions and write origins, and injects the internal token server-side. Start it using the [dashboard README](frontend/README.md#start-locally). It calls the following API endpoints.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/leads` | Search and filter leads with pagination |
| `GET /api/leads/{lead_id}` | Return lead details, sources, and generated outputs |
| `GET /api/campaigns` | List campaigns, statuses, and next runs |
| `GET /api/campaigns/{campaign_id}` | Show one campaign and its schedule |
| `GET /api/dashboard/stats` | Count authorized leads, active campaigns, pending deliveries, and delivered messages |
| `GET /api/packaging/jobs` | List WhatsApp delivery packages and receipts |
| `GET /api/campaigns/{campaign_id}/runs` | Inspect run outcomes and counts |
| `GET /api/settings?chat_id={chat_id}` | Read the two agent settings |
| `PATCH /api/settings?chat_id={chat_id}` | Update one or both settings in one transaction |

## 8. Operations and documentation

- Keep the OpenAI API key and WhatsApp session data in private runtime configuration. Document environment variable names and setup steps with placeholders. Limit logged data to useful operational metadata and redact credentials and private message contents.
- Tag logs with campaign, run, and delivery IDs. Record scrape results by source, deduplication counts, pending sends, and errors. Use those records to distinguish provider disconnects, scraper failures, model failures, and legitimate zero-result runs.
- Version the database schema, input/output contracts, and scraper templates. Document migration and backup/restore steps, how scheduling resumes after a restart, and how to inspect or retry failed runs and deliveries.
- Document local setup, browser dependencies for both scraper engines, the existing WhatsApp connection procedure, OpenAI configuration, API endpoints, and safe template editing.
- Verify the end-to-end path with an authorized test chat and fixture data. Cover missing request fields, explicit sources and schedules, validation failure, the 50-entry merge boundary, a restart with pending work, duplicate suppression, a provider disconnect, and all four toggle combinations.

## Run the connected backend

Use Python 3.11.5 or later and install `backend/requirements.txt`. The project-root `.env` contains the shared API and WhatsApp settings. Add `OPENAI_API_KEY` for the model workers. For live WhatsApp, run `node backend/whatsapp/bridge.mjs --pair` and scan the QR code on the local pairing page with WhatsApp Linked Devices. Pairing fills in the self-chat and allowlist automatically. The API, Python workers, dashboard gateway, and standalone bridge read `.env` on startup. Values already set in the process environment take precedence. Start the API with `python -m uvicorn backend.main:create_app --factory --host 127.0.0.1 --port 8000`. Run each worker in its own terminal with the same Python environment.

```powershell
python -m backend.json_fit.worker
python -m backend.planner.worker
python -m backend.scheduler.worker
python -m backend.coding.worker
python -m backend.scraper.worker
python -m backend.packaging.worker
python -m backend.summary.worker
python -m backend.drafting.worker
python -m backend.whatsapp.worker
```

## 9. Implementation dependencies

The bridge uses the personal assistant's WhatsApp Web client for inbox and outbox traffic. Live setup requires a connected WhatsApp session and the loopback inbox URL described in the [WhatsApp setup](backend/whatsapp/README.md#configure-the-whatsapp-web-bridge). The supplied Playwright and Selenium scripts have been adapted and registered. Target sites with different listing layouts or navigation may need a site-specific extraction profile.
