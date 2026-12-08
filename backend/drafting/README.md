# Drafting agent

The drafting agent writes a short first-contact message for the user to review and edit. It uses the lead snapshot, campaign criteria, and saved scraper observations. The result includes the draft, source citations, the parent campaign and chat, and `requires_review: true`.

## Connections

- The deduplication and forwarding stage can submit a drafting job using the same canonical lead ID and observation sequence IDs as the summary job. Each agent has an independent queue.
- The API derives the authorized chat from the campaign and checks that every observation belongs to that chat. A job snapshots the chat's drafting setting when it is accepted. Drafting defaults to enabled.
- The LangGraph worker prepares a bounded evidence payload, calls OpenAI through LangChain, and validates citations against stored observation IDs. It sends contact-availability flags for structured contact fields. Source URLs are resolved from SQLite after the model call.
- A result may contain at most 480 characters in one plain-text paragraph. The default is an English, professional introduction. The optional drafting context supplies the real sender name, business, outreach purpose, language, and tone. With no purpose, the requested draft uses a neutral introduction and one low-pressure next step.
- A `ready` result includes the reviewable draft. A `skipped` or `failed` result keeps the lead snapshot and sources available for packaging. The drafting worker writes to SQLite. The separate packager will assemble the user's WhatsApp message.

## API

Use the existing internal bearer token. Campaigns, job results, and settings are scoped to the configured chats.

| Operation | Purpose |
| --- | --- |
| `POST /api/drafting/jobs` | Submit a canonical lead. Returns `202` for a new job or `200` for an existing job for the same chat and lead ID. |
| `GET /api/drafting/jobs/{job_id}` | Read a job, its optional drafting context, evidence, and result. |
| `GET /api/drafting/results?after=0&limit=25` | Read completed jobs in completion order. Optionally filter by `chat_id`. |
| `GET /api/drafting/settings/{chat_id}` | Read the drafting toggle for a chat. |
| `PATCH /api/drafting/settings/{chat_id}` | Set the toggle with `{"enabled": false}` or `{"enabled": true}`. |

The submission below uses a hypothetical campaign, sender, and observation ID.

```json
{
  "campaign_id": "<saved campaign ID>",
  "lead_id": "lead-123",
  "lead": {"name": "Market Road Bookshop", "location": "Lahore"},
  "observation_sequences": [42],
  "context": {
    "sender_name": "Sara",
    "sender_business": "Book Supply",
    "purpose": "Discuss wholesale book orders",
    "language": "English",
    "tone": "friendly"
  }
}
```

Valid tones are `professional`, `friendly`, and `concise`. The first accepted job fixes the lead snapshot, evidence, and drafting context. A duplicate returns that job. The result feed has its own `completion_sequence` and `next_cursor`. A packager can save its cursor after processing the batch and match drafting and summary results by chat and canonical lead ID.

SQLite stores the drafting job in `drafting_jobs`, provenance links in `drafting_job_observations`, and the cursor in `drafting_completions`. The shared `chat_agent_settings` table uses independent agent keys. A disabled job completes as `skipped` without a model call. A worker recovers expired leases and retries transient or invalid model responses up to the attempt limit.

## Run locally

Use the same SQLite settings as the API and set `OPENAI_API_KEY` privately in the drafting worker's environment. Start the worker from the project root.

```powershell
.\.venv\Scripts\python.exe -m backend.drafting.worker
```

Pass `--once` to process one eligible job. Both the API and worker apply the shared schema, including `database/migrations/010_drafting.sql`.

| Variable | Default |
| --- | --- |
| `LEADGEN_DRAFTING_MODEL` | `gpt-5-nano` through December 10, 2026 UTC, then `gpt-6-luna` |
| `LEADGEN_DRAFTING_LEASE_SECONDS` | `120` |
| `LEADGEN_DRAFTING_MAX_ATTEMPTS` | `3` |

The default switches as requests are sent, including in a running worker. GPT-5 nano uses minimal reasoning and GPT-6 Luna uses effort `none`. Setting the model explicitly overrides the scheduled default. [OpenAI retirement schedule](https://developers.openai.com/api/docs/deprecations)

Run `python -m unittest discover -s backend/tests -v` to verify both agents. The tests cover context persistence, evidence references, independent settings, failed-job fallback, and the review-only result.

- Agent orchestration and model integration. [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) · [LangChain ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai)
