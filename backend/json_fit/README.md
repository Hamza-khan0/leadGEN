# JSON FIT request parser

JSON FIT extracts the user's stated lead criteria and schedule from WhatsApp text. It stores a versioned JSON result for the planner. The planner supplies missing values, selects sources when needed, and decides the final schedule.

## Connections

| Connection | How it works |
| --- | --- |
| WhatsApp inbox → JSON FIT | The existing `POST /api/whatsapp/inbound` route saves raw text. The worker claims that record from SQLite and uses the inbox ID as the parse ID. |
| JSON FIT → OpenAI | A LangChain `ChatOpenAI` adapter uses OpenAI Structured Outputs with the extraction schema. The model receives the user's message text and any linked clarification context. The adapter does not send internal chat or message IDs. |
| JSON FIT → planner | The planner reads ready records from `GET /api/json-fit/requests` using a sequence cursor. |
| JSON FIT → WhatsApp outbox | Conflicts produce a short question for the original WhatsApp chat. The result, outbox message, and inbox acknowledgment commit together. |

The WhatsApp table holds original text and provider identifiers. `json_fit_results.inbound_id` references the corresponding inbox message and is unique. `parent_inbound_id` links a clarification answer to the request or answer that triggered the question. `root_inbound_id` identifies the first message in that request. The original request remains available in the inbox. The worker does not invoke a planner or open a WhatsApp session.

## Request JSON

A ready record contains a `request` object. Unspecified scalar values are `null` and unspecified lists are `[]`. Explicit sources retain the URL, page name, or site name given by the user. Complete dates use `YYYY-MM-DD` and explicit local times use 24-hour `HH:MM`. Relative dates, weekday restrictions, durations, or time windows stay in `schedule_notes` for the planner. Additional explicit requirements that have no dedicated field go in `additional_requirements`.

```json
{
  "schema_version": 1,
  "business_type": "coffee shops",
  "locations": ["Lahore"],
  "requested_sources": ["https://example.com/shops"],
  "lead_criteria": ["public business email"],
  "runs_per_day": 2,
  "run_times_local": [],
  "timezone": null,
  "start_date_local": null,
  "end_date_local": null,
  "max_leads_per_run": null,
  "schedule_notes": ["until next Friday"],
  "additional_requirements": []
}
```

The model output is validated in Python. A nonpositive frequency or lead cap, an explicit count that conflicts with the list of times, or reversed dates triggers a clarification. The model can also identify a conflict and generate a question. Unrelated messages are marked `ignored` and do not produce planner work.

## Clarifications and retries

A clarification includes a reference like `FIT-<inbound_id>`. Start the answer with that exact reference, followed by the answer. The worker accepts a reference only for an open clarification in the same chat. It passes the prior request text and linked answers to the extractor. One answer can advance each clarification. If the answer is still unclear, the next question has a new reference. Invalid or reused references get a short status message in the submitting chat.

Transient provider errors and invalid model output use the existing inbox retry limit and backoff. The original record remains available if the attempts are exhausted. A rejected API configuration stops the worker after recording the error on the claimed inbox message. Check `GET /api/whatsapp/inbound/{message_id}` for status and a short error code. A crash before the commit leaves the result and its reply uncommitted so the inbox can retry safely.

The [planner worker](../planner/README.md) can also register an open question against a ready JSON FIT record. Answers use the same FIT reference and create a linked record for planning.

## Planner API

Use the same internal bearer token as the WhatsApp module.

| Method and path | Result |
| --- | --- |
| `GET /api/json-fit/requests?after=0&limit=25` | Ready records sorted by sequence, with `next_cursor`. Default limit is 25 and the maximum is 100. |
| `GET /api/json-fit/requests/{inbound_id}` | A specific parse result, with its request JSON when ready or its clarification status and question. |

Both routes are scoped to configured chats. Each record includes its sequence, the inbox, root and parent IDs, the originating chat, and the inbox receipt timestamp in UTC. For a clarification chain, look up parent results for earlier receipt timestamps when interpreting relative schedule notes. A planner consumer should save the originating inbox ID with the plan, handle repeat reads idempotently, and persist its cursor only after it has durably handled the records. A newly completed clarification enters the feed at its own sequence.

## Run locally

Install the backend requirements and start the FastAPI server using the [WhatsApp module setup](../whatsapp/README.md). Set `OPENAI_API_KEY` in the worker's private environment and give the worker the same database path and WhatsApp settings as the server. The optional `LEADGEN_JSON_FIT_MODEL` setting defaults to `gpt-4.1-mini`. Use a model that supports Structured Outputs.

Run the worker from the project root in a second terminal.

```powershell
.\.venv\Scripts\python.exe -m backend.json_fit.worker
```

Pass `--once` to process at most one eligible message. The worker applies the SQLite migrations at startup and polls for inbox work every two seconds when idle. Submit a sample text through the WhatsApp inbound route using an allowed test chat, then inspect the planner feed or query the result by its returned inbox ID.

Run the integration tests with `python -m unittest discover -s backend/tests -v`. They use temporary SQLite databases and a mocked OpenAI endpoint, so they run without WhatsApp or a live API key.

- OpenAI API setup and Structured Outputs. [Quickstart](https://developers.openai.com/api/docs/quickstart) · [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)
- LangChain OpenAI adapter. [ChatOpenAI documentation](https://docs.langchain.com/oss/python/integrations/chat/openai)
