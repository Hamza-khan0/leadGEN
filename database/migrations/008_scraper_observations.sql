BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS scraper_source_results (
    run_id TEXT NOT NULL REFERENCES scraper_runs(id),
    source_index INTEGER NOT NULL,
    seed_url TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok','partial','failed','skipped')),
    pages INTEGER NOT NULL,
    error_code TEXT,
    retryable INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, source_index)
);

CREATE TABLE IF NOT EXISTS source_observations (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES scraper_runs(id),
    source_index INTEGER NOT NULL,
    observation_key TEXT NOT NULL,
    source_url TEXT NOT NULL,
    source_record_id TEXT,
    observed_at REAL NOT NULL,
    observation_json TEXT NOT NULL,
    UNIQUE (run_id, observation_key),
    FOREIGN KEY (run_id, source_index) REFERENCES scraper_source_results(run_id, source_index)
);

CREATE INDEX IF NOT EXISTS source_observations_run
    ON source_observations (run_id, sequence);

COMMIT;
