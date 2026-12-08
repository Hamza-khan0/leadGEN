BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS coding_jobs (
    campaign_id TEXT PRIMARY KEY REFERENCES campaign_plans(campaign_id),
    plan_version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('preparing','waiting_for_templates','retry','failed','ready')),
    attempts INTEGER NOT NULL,
    available_at REAL NOT NULL,
    registry_fingerprint TEXT NOT NULL,
    claim_token TEXT,
    lease_until REAL,
    error_code TEXT,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS scraper_artifacts (
    reference TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL UNIQUE REFERENCES coding_jobs(campaign_id),
    plan_version INTEGER NOT NULL,
    engine TEXT NOT NULL CHECK (engine IN ('playwright','selenium')),
    template_revision TEXT NOT NULL,
    script_sha256 TEXT NOT NULL,
    config_json TEXT NOT NULL,
    script TEXT NOT NULL,
    smoke_observation_count INTEGER NOT NULL,
    created_at REAL NOT NULL
);

COMMIT;
