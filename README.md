# leadGEN

**Send a WhatsApp message describing the leads you want, and leadGEN plans a campaign, builds and schedules a scraper for it, and sends each new lead back to the same chat with a summary and a draft opening message.**

![Python](https://img.shields.io/badge/Python-3.11.5%2B-3776AB) ![FastAPI](https://img.shields.io/badge/FastAPI-API-009688) ![LangGraph](https://img.shields.io/badge/LangGraph-agents-1C3C3C) ![SQLite](https://img.shields.io/badge/SQLite-durable%20queue-003B57) ![React](https://img.shields.io/badge/React-19-61DAFB)

[Why](#why-this-exists) | [What it does](#what-it-does) | [Architecture](#architecture) | [Agent communication](#how-the-agents-communicate) | [Decisions](#engineering-decisions-worth-noting) | [Getting started](#getting-started) | [Status](#status-and-limitations)

## Why this exists

Finding business leads from public listings is repetitive: decide where to look, check the same pages again, discard the businesses already seen, and write a first message for each new one. leadGEN turns that into a campaign requested in plain language. Because a campaign runs for days across several processes, most of the engineering goes into making sure that no request, run or lead is lost or sent twice when something crashes.

## What it does

- Extracts a structured lead request from a WhatsApp conversation and asks a follow-up question when details are missing.
- Builds a campaign plan with dates, daily time window, runs per day and lead limits. Values the user stated take priority, and defaults are recorded as assumptions.
- Configures a Playwright or Selenium scraper from a checked-in template, then tests it offline before it can be used.
- Runs scrapers on schedule in a subprocess restricted to approved hosts, with `robots.txt` checks and request pacing.
- Deduplicates observations into canonical leads for each chat.
- Writes a short summary and a draft message for each lead, both tied to stored evidence. Either step can be switched off per chat.
- Returns one WhatsApp message per lead and records the delivery outcome.
- Provides a React dashboard for campaigns, leads, deliveries and settings.

## Architecture

```mermaid
flowchart TD
    U["User on WhatsApp"] <--> B["bridge.mjs (Node)"]
    B -->|"POST /api/whatsapp/inbound"| API["FastAPI (backend/main.py)"]
    API --> DB[("SQLite file (WAL)")]
    DB <--> J["JSON FIT worker"]
    DB <--> P["Planner worker"]
    DB <--> S["Scheduler worker"]
    DB <--> C["Coding worker"]
    DB <--> X["Scraper worker"]
    DB <--> K["Packaging worker"]
    DB <--> SU["Summary worker"]
    DB <--> D["Drafting worker"]
    DB <--> W["WhatsApp delivery worker"]
    W -->|"POST /send"| B
    UI["React dashboard"] --> G["Node gateway (frontend/server.mjs)"]
    G --> API
```

The backend is one API process and nine worker processes sharing one SQLite database.

## How the agents communicate

**Agents never call each other.** Each worker claims a row that is ready for it, does its work, and writes the next worker's row in the same transaction that completes its own claim. The database is both the queue and the record of what happened.

Four components are LangGraph agents: planner, coding, summary and drafting. JSON FIT is a single structured-output model call. The scheduler, scraper, packager and delivery worker are ordinary deterministic Python.

| Component | Job | Receives | Produces | Hands off to |
|---|---|---|---|---|
| [WhatsApp bridge](backend/whatsapp/bridge.mjs) | Accept messages from allowed chats | WhatsApp event | Inbound `whatsapp_messages` row, through the API | JSON FIT |
| [JSON FIT](backend/json_fit/service.py) | Turn a conversation into a request | Inbound message | `json_fit_results` row containing a `LeadRequest`, or a clarification | Planner, or the user |
| [Planner](backend/planner/agent.py) | Turn the request into a schedule | Ready `json_fit_results` | `campaign_plans` row containing a `CampaignPlan`, plus two `planner_handoffs` rows | Scheduler and Coding |
| [Scheduler](backend/scheduler/service.py) | Stage the schedule and create due runs | `planner_handoffs` (`scheduler`) | `campaign_schedules`, then `scraper_runs` | Scraper |
| [Coding](backend/coding/agent.py) | Configure and test a scraper | `planner_handoffs` (`coding`) | `scraper_artifacts` with a SHA-256 checksum | Scraper |
| [Scraper](backend/scraper/service.py) | Run the artifact | Queued `scraper_runs` | `source_observations` and `scraper_source_results` | Packaging worker |
| [Lead store](backend/leads/store.py) | Deduplicate and forward leads | New `source_observations` | `canonical_leads`, `summary_jobs`, `drafting_jobs`, `packaging_jobs` | Summary and Drafting |
| [Summary](backend/summary/agent.py) | Summarise against the request | `summary_jobs` | `GroundedSummary` | Packager |
| [Drafting](backend/drafting/agent.py) | Draft an opening message | `drafting_jobs` | `GroundedDraft` | Packager |
| [Packager](backend/packaging/store.py) | Join both results | Terminal summary and drafting jobs | Outbound `whatsapp_messages` row | Delivery |
| [Delivery](backend/whatsapp/delivery.py) | Send and record the outcome | Outbound `whatsapp_messages` | Sent, retry, failed or uncertain status | User |

### The claim protocol

1. A worker opens a write transaction, selects a ready row, and sets a `claim_token` and a `lease_until` time.
2. It works outside the transaction, so a slow model call does not hold the database lock.
3. It completes the row only if its token is still current. The result and any downstream rows commit together.
4. If the worker dies, the lease expires and the job becomes recoverable. A late worker with an old token is rejected.

The tables are defined in [database/migrations](database/migrations), and [backend/storage.py](backend/storage.py) applies them.

### One request, end to end

```mermaid
sequenceDiagram
    actor User
    participant WA as WhatsApp bridge
    participant DB as SQLite
    participant JF as JSON FIT
    participant PL as Planner
    participant SC as Scheduler
    participant CO as Coding
    participant SR as Scraper
    participant PK as Packaging
    participant AG as Summary and Drafting
    participant DL as Delivery
    User->>WA: Describe the leads wanted
    WA->>DB: whatsapp_messages (inbound, queued)
    JF->>DB: Claim message, write json_fit_results
    PL->>DB: Claim result, write campaign_plans and 2 planner_handoffs
    par Schedule
        SC->>DB: campaign_schedules, handoff ready
    and Scraper
        CO->>DB: scraper_artifacts, handoff ready
    end
    Note over DB: Campaign activates when both handoffs are ready
    SC->>DB: scraper_runs (queued) at the due time
    SR->>DB: Claim run, write source_observations
    PK->>DB: canonical_leads and summary, drafting, packaging jobs
    AG->>DB: GroundedSummary and GroundedDraft
    PK->>DB: whatsapp_messages (outbound, queued)
    DL->>DB: Claim outbound message
    DL->>WA: POST /send with idempotency key
    WA->>User: One message for the lead
```

### Failures and human gates

- **Retries:** failed jobs back off exponentially, from 5 seconds up to 5 minutes, with a limited number of attempts (3 or 5 depending on the worker).
- **False readiness:** the planner store refuses a "ready" receipt unless the schedule or artifact it refers to exists.
- **Overlapping runs:** a unique partial index allows one in-flight run per campaign. Missed slots collapse into the latest one.
- **Failed summary or draft:** the lead is still delivered, marked "Summary unavailable" or "Draft unavailable".
- **Uncertain delivery:** if a send may have succeeded, it is marked `uncertain` and never resent automatically. It is reconciled against the bridge's receipt or by an operator.
- **Human gates:** unclear requests pause for an answer. Drafts are returned to the user for review, and the system never contacts a lead.

## Tech stack

| Layer | Technology | Used for |
|---|---|---|
| API | FastAPI, Pydantic 2, Uvicorn | Authenticated internal endpoints and contracts |
| Agents | LangGraph, LangChain OpenAI, OpenAI SDK | Agent graphs and structured output |
| Storage and queue | SQLite in WAL mode | State, leases and handoffs |
| Scheduling | APScheduler | Waking at due times, with SQLite as the source of truth |
| Scraping | Playwright, Selenium, Beautiful Soup, Protego | Browsing, parsing and `robots.txt` |
| Messaging | Node.js, `whatsapp-web.js` | WhatsApp bridge |
| Dashboard | React 19, TypeScript, Vite | Operator interface |

## Engineering decisions worth noting

- **SQLite as the queue.** Jobs and business data commit in one transaction without a separate broker. The cost is a single-machine design with one writer at a time.
- **The model configures scrapers but does not write them.** The coding agent returns a typed `Adaptation`, and Python inserts it into one marked line of a template. This limits which page layouts are supported, but no model-written code is executed.
- **Artifacts are tested, then pinned.** Each scraper runs against an offline fixture with network access blocked. Its checksum is verified again before every run.
- **Citations are checked in code.** Summaries and drafts must cite observation numbers that exist. The model is told whether contact details exist, but is not given their values.
- **Uncertain is a delivery state.** Avoiding duplicate messages was chosen over automatic retry, so some cases need a manual check.

## Project structure

```text
backend/
  main.py            FastAPI application
  storage.py         SQLite connections and migrations
  whatsapp/          Bridge, inbox/outbox store, delivery worker
  json_fit/          Request extraction and clarification
  planner/           Campaign planning and handoffs
  scheduler/         Durable schedules and due runs
  coding/            Scraper configuration, templates, offline tests
  scraper/           Subprocess runtime, network limits, parsing
  leads/             Identity matching and canonical leads
  lead_agents/       Shared job and evidence code
  summary/ drafting/ packaging/
  tests/
database/migrations/ SQL schema, 001 to 012
frontend/            React dashboard and Node gateway
workflow.md          Detailed design notes
```

`scrapp.py` and `internet_tool.py` are separate command-line utilities and are not part of this pipeline.

## Getting started

**Prerequisites:** Python 3.11.5 or newer, Node.js 22.12 or newer, and an OpenAI API key. Live WhatsApp also needs a `whatsapp-web.js` installation, which this repository does not include (see [Status](#status-and-limitations)).

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
$env:PLAYWRIGHT_BROWSERS_PATH = "$PWD\.runtime\browsers"
python -m playwright install chromium
```

macOS or Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
PLAYWRIGHT_BROWSERS_PATH="$PWD/.runtime/browsers" python -m playwright install chromium
```

Create a `.env` file in the repository root:

| Variable | Purpose | Required |
|---|---|---|
| `LEADGEN_WHATSAPP_TOKEN` | Bearer token for the internal API | Yes |
| `LEADGEN_WHATSAPP_CHATS` | Comma-separated allowed chat IDs | Yes |
| `OPENAI_API_KEY` | Model access for the five model-backed workers | For those workers |
| `LEADGEN_WHATSAPP_BRIDGE_URL` | Bridge address, `http://127.0.0.1:8790` | For delivery |
| `LEADGEN_WHATSAPP_BRIDGE_TOKEN` | Bearer token for the bridge | For delivery |
| `LEADGEN_WHATSAPP_INBOUND_URL` | `http://127.0.0.1:8000/api/whatsapp/inbound` | To receive messages |
| `LEADGEN_PERSONAL_ASSISTANT_DIR` | Folder that provides `whatsapp-web.js` | If not in the default location |
| `LEADGEN_DB_PATH` | Database path, default `.runtime/leadgen.sqlite3` | No |

Model, planner, lease and timeout overrides are described in the component READMEs, such as [planner](backend/planner/README.md) and [scraper](backend/scraper/README.md).

Start the API (interactive docs at `http://127.0.0.1:8000/docs`):

```bash
python -m uvicorn backend.main:create_app --factory --host 127.0.0.1 --port 8000
```

Start each worker in its own terminal. Add `--once` to process a single pass:

```bash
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

Link WhatsApp once using the local pairing page at `http://127.0.0.1:8791`, then run the bridge:

```bash
node backend/whatsapp/bridge.mjs --pair
node backend/whatsapp/bridge.mjs
```

Build and start the dashboard at `http://127.0.0.1:4173`:

```bash
cd frontend
npm ci
npm run account:create
npm run build
npm start
```

## Testing

```bash
pip install httpx
python -m unittest discover -s backend/tests -v
node --test backend/whatsapp/bridge.test.mjs
```

The tests simulate model, WhatsApp and website responses. They do not exercise the live services.

## Status and limitations

- This is a local, single-machine project. The repository contains no deployment configuration and no record of a verified live end-to-end run.
- The bridge loads `whatsapp-web.js` from a separate project, so a fresh clone cannot connect to WhatsApp without supplying it. The library is an unofficial WhatsApp client.
- Sources work best as URLs. The template alias lists are empty, so a source given only by name waits in `waiting_for_templates`.
- The generic templates read listing cards and JSON-LD structured data. Other layouts are reported as `unsupported_layout`.
- Search terms are advisory. The generic templates do not use them to filter results.
- Campaign plans cannot be revised yet, so `plan_version` is always 1.
- Users are responsible for following the terms of the sites they configure and the privacy rules that apply to contact data.
