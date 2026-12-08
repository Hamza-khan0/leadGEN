# Summary agent

The summary agent takes one canonical lead, the campaign criteria, and saved scraper observations. It returns a short factual briefing, a separate match assessment, and citations that point to the original observations. The result includes the normalized lead and its original campaign and chat IDs so the packager can use it alongside a draft.

## Connections

- The future deduplication and forwarding stage submits the stable canonical lead ID, campaign ID, lead snapshot, and up to 12 observation sequence IDs from the scraper feed.
- The API resolves the originating chat from the saved campaign and checks that each observation belongs to that chat. Observations from another campaign in the same chat can support a merged lead.
- Admission snapshots the chat's summary setting. It defaults to enabled. An enabled job enters the durable queue. A disabled job completes as `skipped` and exposes the lead snapshot and sources immediately. Setting changes apply to new jobs.
- The LangGraph worker calls the OpenAI model through LangChain with the saved evidence and campaign criteria. The worker passes contact-availability flags for the structured contact fields. Scraped evidence text is treated as untrusted data.
- The agent accepts citations only from the provided observation IDs and maps them to source URLs from SQLite. The model outputs a summary of at most 420 characters and a reason of at most 300 characters. Match status is `supported`, `partial`, or `unclear`.
- The packager can consume the terminal result feed. A `ready` job includes the summary. A `skipped` or `failed` job includes the raw lead snapshot and sources for delivery. The summary worker's side effect is saving the outcome in SQLite.

## API

All five operations require the shared internal bearer token. Campaigns, jobs, and settings are scoped to the configured chats.

| Operation | Purpose |
| --- | --- |
| `POST /api/summary/jobs` | Submit a lead for one chat. Returns `202` for a new job or `200` with the existing job for the same chat and lead ID. |
| `GET /api/summary/jobs/{job_id}` | Read the job, lead snapshot, status, attempts, evidence, and any summary. |
| `GET /api/summary/results?after=0&limit=25` | Read terminal jobs in completion order. Optionally filter by `chat_id`. |
| `GET /api/summary/settings/{chat_id}` | Read the chat's summary toggle. |
| `PATCH /api/summary/settings/{chat_id}` | Set the toggle with `{"enabled": false}` or `{"enabled": true}`. |

A job submission looks like this.

```json
{
  "campaign_id": "<saved campaign ID>",
  "lead_id": "lead-123",
  "lead": {
    "name": "Market Road Bookshop",
    "location": "Lahore",
    "business_email": "info@example.com"
  },
  "observation_sequences": [42]
}
```

The first submission for a chat and canonical lead ID fixes the campaign, evidence, and lead snapshot for that delivery. Repeating it returns the same job. Each terminal job has a `completion_sequence` assigned when it completes. The packager can save `next_cursor` after it processes a batch. Completion order allows a skipped job to appear before an older queued job without hiding the eventual result of the older job.

SQLite stores the chat toggle in `chat_agent_settings`, the job and output in `summary_jobs`, the source links in `summary_job_observations`, and the terminal sequence in `summary_completions`. Leases prevent concurrent workers from saving conflicting outputs. Transient errors and invalid output use bounded retries. Exhausted jobs are published as failed with their lead snapshot.

## Run locally

Use the same SQLite settings as the API and set `OPENAI_API_KEY` privately for the summary worker. Start the worker from the project root.

```powershell
.\.venv\Scripts\python.exe -m backend.summary.worker
```

Pass `--once` to process a single eligible job. Both entry points initialize the shared schema, including `database/migrations/009_summary.sql`. Jobs for disabled chats can complete through the API while the worker is stopped.

| Variable | Default |
| --- | --- |
| `LEADGEN_SUMMARY_MODEL` | `gpt-5-nano` through December 10, 2026 UTC, then `gpt-6-luna` |
| `LEADGEN_SUMMARY_LEASE_SECONDS` | `120` |
| `LEADGEN_SUMMARY_MAX_ATTEMPTS` | `3` |

The default switches as requests are sent, including in a running worker. GPT-5 nano uses minimal reasoning and GPT-6 Luna uses effort `none`. Setting the model explicitly overrides the scheduled default. [OpenAI retirement schedule](https://developers.openai.com/api/docs/deprecations)

Run `python -m unittest discover -s backend/tests -v` to verify the agent with local observations and simulated model responses.

- Agent orchestration and model integration. [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) · [LangChain ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai)
