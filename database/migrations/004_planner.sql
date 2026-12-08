BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS planner_jobs (
    inbound_id TEXT PRIMARY KEY REFERENCES json_fit_results(inbound_id),
    status TEXT NOT NULL CHECK (status IN ('planning','retry','needs_clarification','planned','failed')),
    attempts INTEGER NOT NULL,
    available_at REAL NOT NULL,
    claim_token TEXT,
    lease_until REAL,
    error_code TEXT,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS planner_jobs_queue ON planner_jobs (status, available_at, lease_until);

CREATE TABLE IF NOT EXISTS campaign_plans (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL UNIQUE,
    inbound_id TEXT NOT NULL UNIQUE REFERENCES planner_jobs(inbound_id),
    root_inbound_id TEXT NOT NULL UNIQUE REFERENCES json_fit_results(inbound_id),
    plan_json TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS planner_handoffs (
    campaign_id TEXT NOT NULL REFERENCES campaign_plans(campaign_id),
    consumer TEXT NOT NULL CHECK (consumer IN ('scheduler','coding')),
    status TEXT NOT NULL CHECK (status IN ('pending','ready','failed')),
    reference TEXT,
    error_code TEXT,
    updated_at REAL NOT NULL,
    PRIMARY KEY (campaign_id, consumer)
);

COMMIT;
