# Planner agent

The planner turns a ready JSON FIT request into one campaign plan. A LangGraph workflow prepares the time-zone context, asks a LangChain OpenAI advisor to interpret gaps, and validates the result in Python. Explicit business criteria, locations, sources, times, dates, and caps take precedence. The advisor suggests public sources for requests without named sources. Source suggestions are recorded with their rationale and still need to be resolved or verified during scraper preparation.

## Connections and state

1. The planner worker claims ready records from the shared SQLite database. Each planner job links to one `json_fit_results.inbound_id`. Concurrent workers use an expiring claim and a bounded retry policy.
2. When planning needs a clarification, the worker registers a question with JSON FIT and queues a WhatsApp reply in the original chat. Replying with the supplied `FIT-<inbound_id>` reference advances the same request. JSON FIT links the answer to its parent and root IDs. The linked answer becomes the next planner job when it is ready.
3. Once the plan is valid, the worker commits the plan, scheduler handoff, coding handoff, and WhatsApp confirmation together. The same transaction marks the planner job as planned. The campaign ID is the original root inbox ID and remains stable through clarifications. The plan records the final inbox ID whose parsed request was used and carries `plan_version: 1`.
4. The [APScheduler worker](../scheduler/README.md) consumes its handoff and stages the schedule. Its ready receipt identifies the persisted schedule. The [coding agent](../coding/README.md) consumes its own handoff and returns a reference to the validated scraper version. The scheduler can install run triggers when both receipts are ready and the schedule still has future slots.

SQLite stores jobs in `planner_jobs`, plans in `campaign_plans`, and the two receipts in `planner_handoffs`. Planner questions are stored in `json_fit_questions` and linked to the original JSON FIT row. The WhatsApp inbox and outbox retain the original chat association. The worker does not run a scraper or create APScheduler triggers.

## Plan payload

| Section | Data |
| --- | --- |
| Campaign identity | Record sequence, campaign ID, originating chat, final inbox ID, root inbox ID, creation time, and plan version |
| Collection criteria | Business type, locations, required lead fields or filters, additional requirements, and the maximum leads per run |
| Sources | Original or suggested name or URL, origin (`user` or `planner`), and reason. A named source is an unresolved reference until scraper preparation. |
| Schedule | Canonical time zone, inclusive local start and end dates, ISO weekdays, sorted local `HH:MM` times, runs per scheduled day, first future run in UTC, and exclusive end in UTC |
| Operating assumptions | Defaults and inferences used, single-run concurrency, and the coalesce-one-within-window misfire policy |
| Handoff state | Separate scheduler and coding receipts plus `activation_ready`, which is true only when both are ready |

IANA zone names, explicit UTC offsets, UTC, and common Pakistan time aliases are supported. Missing durations default to seven local calendar days. Missing daily frequencies default to one run per scheduled day. When only a frequency is given, the planner distributes runs within the local window. The first-run calculation skips past slots and nonexistent local times and uses the first occurrence of a repeated local time. At activation, the scheduler should calculate future slots against the current clock and honor the exclusive UTC end.

## Internal API

Use the same bearer token as the WhatsApp and JSON FIT routes. API results are scoped to the configured WhatsApp chats.

| Method and path | Purpose |
| --- | --- |
| `GET /api/planner/requests/{inbound_id}` | Inspect the planner job, attempts, error, clarification, linked answer, and campaign ID when available. A job appears after the worker first claims the request. |
| `GET /api/planner/campaigns?after=0&limit=25` | List saved plans with their handoff status in sequence order. |
| `GET /api/planner/campaigns/{campaign_id}` | Read a plan and its current activation gate. |
| `GET /api/planner/handoffs/{consumer}?after=0&limit=25` | List pending work for `scheduler` or `coding`. |
| `PUT /api/planner/handoffs/{consumer}/{campaign_id}` | Report a staging or validation result for the plan version. Returns the updated campaign. |

Pages return `next_cursor` and support a maximum of 100 records. The handoff lists contain pending entries. Consumers should poll from `after=0` or complete a fresh pass when revisiting pending work, and stage by `(campaign_id, plan_version)` so a repeated poll can reuse the same artifact. The full campaign list is also available for reconciliation. For a given campaign, the scheduler checks `activation_ready` in the detail route before activation and during recovery.

A successful receipt identifies a persisted artifact or staged schedule for the same campaign and plan version. The planner validates that record before accepting readiness. Use the exact staged schedule reference or the reference returned by the coding artifact API.

```json
{
  "plan_version": 1,
  "status": "ready",
  "reference": "<exact artifact reference from the coding module>"
}
```

A failed receipt supplies an `error_code` such as `template_error` in place of `reference`. An identical receipt can be repeated safely. A recovered failure can be reported ready. Once a ready receipt is saved, a conflicting replacement gets HTTP `409`.

## Run and verify

Install the updated `backend/requirements.txt`, then start the FastAPI and JSON FIT worker processes using their module READMEs. Run the planner worker with the same database and WhatsApp environment and with `OPENAI_API_KEY` set privately.

```powershell
.\.venv\Scripts\python.exe -m backend.planner.worker
```

Add `--once` to process at most one eligible request. The API and planner worker apply the required SQLite migrations at startup. Transient model errors use bounded backoff and exhausted jobs remain visible in the planner request route. If OpenAI rejects the model or API configuration, the worker records an error and exits. The worker uses the configured WhatsApp lease and attempt limits.

| Variable | Default |
| --- | --- |
| `LEADGEN_PLANNER_MODEL` | `gpt-6-sol` |
| `LEADGEN_PLANNER_TIMEZONE` | `Asia/Karachi` |
| `LEADGEN_PLANNER_WINDOW_START` / `LEADGEN_PLANNER_WINDOW_END` | `09:00` / `17:00` |
| `LEADGEN_PLANNER_DEFAULT_DAYS` / `LEADGEN_PLANNER_MAX_DAYS` | `7` / `90` |
| `LEADGEN_PLANNER_MAX_RUNS_PER_DAY` | `24` |
| `LEADGEN_PLANNER_DEFAULT_LEADS` / `LEADGEN_PLANNER_MAX_LEADS` | `50` / `500` |

Run `python -m unittest discover -s backend/tests -v` from the project root. Tests cover explicit input preservation, relative time windows, DST, expired schedules, independent handoff receipts, clarification linking, claim recovery, and transaction rollback. They use temporary SQLite databases and simulated model responses.

- Workflow graph and structured model integration. [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) · [LangChain ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai)
