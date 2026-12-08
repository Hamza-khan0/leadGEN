BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS campaign_schedules (
    campaign_id TEXT PRIMARY KEY REFERENCES campaign_plans(campaign_id),
    plan_version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('staged','blocked','active','completed')),
    end_at REAL NOT NULL,
    activated_at REAL,
    next_run_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS campaign_schedules_active
    ON campaign_schedules (status, next_run_at);

CREATE TABLE IF NOT EXISTS scraper_runs (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    campaign_id TEXT NOT NULL REFERENCES campaign_schedules(campaign_id),
    plan_version INTEGER NOT NULL,
    scraper_reference TEXT NOT NULL,
    scheduled_at REAL NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('queued','running','succeeded','partially_succeeded','failed','skipped')
    ),
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL,
    claim_token TEXT,
    lease_until REAL,
    coalesced_slots INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    result_json TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (campaign_id, plan_version, scheduled_at)
);

CREATE INDEX IF NOT EXISTS scraper_runs_queue ON scraper_runs (status, available_at, scheduled_at);
CREATE INDEX IF NOT EXISTS scraper_runs_history ON scraper_runs (campaign_id, sequence);
CREATE UNIQUE INDEX IF NOT EXISTS scraper_runs_single_inflight
    ON scraper_runs (campaign_id) WHERE status IN ('queued','running');

COMMIT;
