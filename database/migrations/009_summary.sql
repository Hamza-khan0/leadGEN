BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS chat_agent_settings (
    chat_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    updated_at REAL NOT NULL,
    PRIMARY KEY (chat_id, agent)
);

CREATE TABLE IF NOT EXISTS summary_jobs (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    campaign_id TEXT NOT NULL REFERENCES campaign_plans(campaign_id),
    lead_id TEXT NOT NULL,
    lead_json TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    status TEXT NOT NULL CHECK (status IN ('queued','processing','ready','skipped','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL,
    claim_token TEXT,
    lease_until REAL,
    error_code TEXT,
    summary_json TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (chat_id, lead_id),
    CHECK ((status = 'ready') = (summary_json IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS summary_jobs_pending ON summary_jobs (status, available_at, created_at);

CREATE TABLE IF NOT EXISTS summary_job_observations (
    job_id TEXT NOT NULL REFERENCES summary_jobs(id),
    observation_sequence INTEGER NOT NULL REFERENCES source_observations(sequence),
    PRIMARY KEY (job_id, observation_sequence)
);

CREATE TABLE IF NOT EXISTS summary_completions (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL UNIQUE REFERENCES summary_jobs(id)
);

COMMIT;
