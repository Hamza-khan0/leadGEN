# Coding agent

The coding agent claims planner handoffs and prepares a campaign-specific copy of a registered Playwright or Selenium script. LangGraph coordinates configuration and validation. A LangChain OpenAI advisor chooses a compatible engine, a template profile, search terms, and relevant public business fields. Python inserts that structured configuration into a temporary script copy. The planner supplies the campaign scope, source list, and lead cap.

## Register the scraper templates

Place trusted UTF-8 template files in the following layout. Both engines use the same contract. Register whichever templates are available.

```text
backend/coding/templates/
  playwright/
    template.py
    template.json
  selenium/
    template.py
    template.json
```

For a different root, set `LEADGEN_CODING_TEMPLATE_DIR` in the API and worker environments. The registry describes each engine as `available`, `missing`, or `invalid`. It hashes the script and manifest together to identify the template revision.

A manifest supplies profiles that the template implements, optional supported hostnames, and the approved URLs for named sources. An empty host list accepts any validated public URL in the plan. A supplied host list uses exact lowercase hostname matches. Every planned source must fit the selected template.

```json
{
  "profiles": ["directory", "business_listing"],
  "allowed_hosts": ["example.com"],
  "source_aliases": {
    "Bookseller directory": "https://example.com/directory"
  }
}
```

The name in a source alias matches case-insensitively. URL sources retain the planner's exact URL. An unresolved name or unsupported host keeps the job waiting for a compatible template. A template revision change makes the job eligible again.

The Python script needs the following three elements.

- The module-level line `LEADGEN_CONFIG = None  # leadGEN:campaign-config` is the configuration slot. Include it exactly once. The agent replaces that line in the temporary copy. Keep the registered script and manifest as the source revision.
- `scrape(config)` is the runtime entry point. A synchronous or asynchronous function can return a list of lead observations or a structured batch with an outcome per source. See the scraper worker contract for the batch format. The scraper runner will supply the generated `LEADGEN_CONFIG`. Browser startup belongs in this function, so the module can be imported during offline validation.
- `leadgen_smoke(config)` is a synchronous fixture test. Run the template's extraction or normalization path against bundled or inline offline fixture data. Return at least one JSON-compatible observation under the campaign cap. Use one of the configured URLs as the fixture's source URL.

The config carries the engine, profile, exact source URLs and allowed hosts, business type, locations, lead criteria, requirements, lead cap, and advisory search terms and extraction fields. Treat those values as input data in the template. A lead observation requires `name`, `source_url`, and a timezone-aware `observed_at`. The optional fields are `source_record_id`, `location`, `website`, `business_email`, `business_phone`, and an `evidence` list.

## Validation and handoff

The worker verifies the config slot and function names, compiles the adapted copy, and imports it in a time-limited fixture subprocess with a fresh working directory and a minimal environment. The fixture subprocess blocks normal Python socket and child-process operations. The template registry is for trusted local scripts. The scraper worker runs the browser in a temporary process environment and enforces the planned host scope and runtime limits.

After the fixture passes the observation schema, configured source-host and lead-cap checks, the worker stores the exact generated source and config in SQLite. The artifact records the template revision, script SHA-256 digest, and the number of validated fixture observations. It is immutable once published.

The same transaction saves the artifact, marks the job ready, and reports the planner coding handoff as ready with the artifact reference. The planner checks that the artifact belongs to the same campaign and plan version. The scheduler uses this reference alongside its own ready receipt to enable campaign scheduling. A scraper worker can read the reference from a scheduled run claim and fetch the corresponding artifact.

`coding_jobs` relates to `campaign_plans` by campaign ID and plan version. `scraper_artifacts` relates to the coding job and stores the executable snapshot. Expired claims are recovered through the queue. Temporary model errors use bounded retries. A validation failure records an error on the coding job and sends a failed coding receipt to the planner. Template revisions or a retry request can recover a failed job.

## Internal routes

| Route | Purpose |
| --- | --- |
| `GET /api/coding/templates` | Report availability, profile names, and template revision by engine. |
| `GET /api/coding/campaigns/{campaign_id}` | Read preparation status, attempts, error code, and any saved artifact reference. |
| `POST /api/coding/campaigns/{campaign_id}/retry` | Requeue a waiting or failed preparation. |
| `GET /api/coding/artifacts/{reference}` | Read the validated snapshot for a scheduled run. Returns the script text, config, template revision, and digest. |

Use the existing internal backend bearer token. Campaign jobs and artifacts are scoped to authorized chats. The artifact route verifies the script digest before returning it.

## Run and verify

Use the same SQLite database and WhatsApp settings as the API and planner. Set `OPENAI_API_KEY` in the worker's private environment. From the project root, start the worker in its own terminal.

```powershell
.\.venv\Scripts\python.exe -m backend.coding.worker
```

Pass `--once` to process at most one eligible handoff. The API and coding worker apply `database/migrations/006_coding.sql` at startup.

| Variable | Default |
| --- | --- |
| `LEADGEN_CODING_MODEL` | `gpt-6.1-terra` with medium reasoning |
| `LEADGEN_CODING_TEMPLATE_DIR` | `backend/coding/templates` in the project root |
| `LEADGEN_CODING_LEASE_SECONDS` | `120` |
| `LEADGEN_CODING_MAX_ATTEMPTS` | `3` |

Run `python -m unittest discover -s backend/tests -v` from the project root. The coding tests use temporary template files, simulated advisor responses, and real offline fixture subprocesses. They exercise template recovery, both engines, artifact integrity, scheduler gating, and rollback when a handoff fails.

- Workflow and subprocess interfaces. [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) · [Python subprocess documentation](https://docs.python.org/3/library/subprocess.html)
