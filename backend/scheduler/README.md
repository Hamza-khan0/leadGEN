# APScheduler module

The scheduler stages campaign plans, restores their timers, and queues due scraper runs. SQLite stores the schedule position and run history. APScheduler supplies one-shot UTC timers for campaign slots and a periodic reconciliation timer for new handoffs and missed wake-ups.

## Planner and scraper connections

1. The scheduler worker reads pending scheduler handoffs through the existing planner store. It stages each schedule in SQLite and reports a ready receipt with reference `schedule:<campaign_id>:<plan_version>`. Staging and reporting can be repeated after a restart.
2. The scheduler waits for the coding handoff to return a validated scraper reference. A failed coding handoff marks the schedule blocked until coding reports ready. Activation starts from the later readiness timestamp of the two handoffs and respects the planner's first eligible run.
3. Each due slot produces a run with its campaign ID, plan version, scheduled UTC time, and validated scraper reference. The [scraper worker](../scraper/README.md) claims the run, receives the saved campaign plan, and loads the referenced coding artifact.
4. The run queue verifies that the claim points to a ready coding artifact for the exact campaign and plan version. The scraper worker renews its claim while executing, then reports the outcome and lead counts. The dashboard or a backend consumer can inspect the schedule and run history using the read routes.

The `campaign_schedules` table links to `campaign_plans` and saves activation and the next scheduled UTC slot. `scraper_runs` links to the staged schedule and keeps the artifact reference used for that run. The timer is rebuilt from these rows on restart. The FastAPI app exposes state and accepts run claims and results. The scheduler worker owns timing as a separate process.

## Scheduling behavior

- Uses the planner's inclusive local dates, ISO weekdays, local run times, and time zone. Both modules share the same calendar calculation. On daylight-saving transitions, it skips nonexistent local times and uses the first occurrence of a repeated time.
- Dispatches at most one overdue slot per campaign reconciliation while the campaign window is open. It uses the newest due slot and records the number of earlier slots in `coalesced_slots`.
- Keeps one queued or running entry per campaign. If a due slot arrives with a run still queued or running, that slot is recorded as skipped with `previous_run_in_flight`.
- Stops dispatching at the exclusive end of the campaign window. Queued work left at expiry becomes skipped with `campaign_window_ended`. A worker already holding a live lease can finish its run.
- A `completed` schedule has exhausted its slots. The last run can still be queued or executing. The run history carries its outcome separately.

A retry uses the same run ID with bounded exponential backoff. A lost lease closes the run as failed with `run_lease_expired`. The scraper worker should stop execution if it loses its lease, and use the run ID to make downstream writes idempotent.

## Internal routes

All routes require the same backend bearer token and are scoped to configured chats.

| Route | Purpose |
| --- | --- |
| `GET /api/scheduler/campaigns/{campaign_id}` | Read schedule state and the next UTC run time. |
| `GET /api/scheduler/runs?after=0&limit=25` | List run history. The campaign filter is optional. Retry or status updates are available through the individual run route. |
| `GET /api/scheduler/runs/{run_id}` | Read a run's current status, attempts, counts, and error code. |
| `POST /api/scheduler/runs/claim` | Claim eligible work. Returns the run, campaign plan, claim token, and lease expiry. Returns HTTP `204` when there is no work. |
| `POST /api/scheduler/runs/{run_id}/heartbeat` | Renew the lease using `{"claim_token": "..."}`. |
| `POST /api/scheduler/runs/{run_id}/result` | Report `succeeded`, `partially_succeeded`, `failed`, `skipped`, or `retry`. |

An identical result can be repeated with the same token. Expired or superseded claims receive HTTP `409`. Results for failed, skipped, and retry outcomes include an `error_code`. Successful and partially successful results include counts, including zeros for an empty result.

```json
{
  "claim_token": "<token returned by claim>",
  "outcome": "succeeded",
  "counts": {
    "discovered": 12,
    "added": 8,
    "matched": 4
  }
}
```

## Run locally

Install the updated backend requirements and use the same database and WhatsApp environment as the API and planner. Start the scheduler worker in its own terminal from the project root.

```powershell
.\.venv\Scripts\python.exe -m backend.scheduler.worker
```

Pass `--once` to stage and dispatch eligible work in a single reconciliation pass. The worker and API apply `database/migrations/005_scheduler.sql` at startup. The scheduler uses existing plans and requires no OpenAI credentials.

| Variable | Default |
| --- | --- |
| `LEADGEN_SCHEDULER_POLL_SECONDS` | `2` |
| `LEADGEN_SCHEDULER_LEASE_SECONDS` | `120` |
| `LEADGEN_SCHEDULER_MAX_ATTEMPTS` | `3` |

Run `python -m unittest discover -s backend/tests -v` from the project root. Tests use temporary SQLite databases and include a real APScheduler date trigger, handoff gating, restart recovery, expiry, retry, and run reporting.

- APScheduler timer APIs. [Background scheduler](https://apscheduler.readthedocs.io/en/3.x/modules/schedulers/background.html) · [Date trigger](https://apscheduler.readthedocs.io/en/3.x/modules/triggers/date.html)
