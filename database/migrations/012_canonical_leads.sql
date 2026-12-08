BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS canonical_leads (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    chat_id TEXT NOT NULL,
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    merged_into TEXT,
    UNIQUE (id, chat_id),
    FOREIGN KEY (merged_into, chat_id) REFERENCES canonical_leads(id, chat_id),
    CHECK (merged_into IS NULL OR merged_into <> id)
);

CREATE INDEX IF NOT EXISTS canonical_leads_chat ON canonical_leads (chat_id, sequence) WHERE merged_into IS NULL;

CREATE TABLE IF NOT EXISTS canonical_lead_observations (
    observation_sequence INTEGER PRIMARY KEY REFERENCES source_observations(sequence),
    lead_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    FOREIGN KEY (lead_id, chat_id) REFERENCES canonical_leads(id, chat_id)
);

CREATE INDEX IF NOT EXISTS canonical_lead_observations_lead ON canonical_lead_observations (lead_id, observation_sequence);

CREATE TABLE IF NOT EXISTS canonical_lead_keys (
    chat_id TEXT NOT NULL,
    match_key TEXT NOT NULL,
    lead_id TEXT NOT NULL,
    PRIMARY KEY (chat_id, match_key, lead_id),
    FOREIGN KEY (lead_id, chat_id) REFERENCES canonical_leads(id, chat_id)
);

CREATE INDEX IF NOT EXISTS canonical_lead_keys_lead ON canonical_lead_keys (lead_id, match_key);

CREATE TABLE IF NOT EXISTS lead_ingest_state (
    chat_id TEXT PRIMARY KEY,
    last_sequence INTEGER NOT NULL DEFAULT 0,
    entries_since_review INTEGER NOT NULL DEFAULT 0 CHECK (entries_since_review BETWEEN 0 AND 49)
);

CREATE TABLE IF NOT EXISTS lead_review_queue (
    chat_id TEXT NOT NULL,
    match_key TEXT NOT NULL,
    PRIMARY KEY (chat_id, match_key)
);

CREATE TABLE IF NOT EXISTS lead_forwarding (
    lead_id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    campaign_id TEXT NOT NULL REFERENCES campaign_plans(campaign_id),
    first_observation INTEGER NOT NULL REFERENCES source_observations(sequence),
    package_id TEXT UNIQUE REFERENCES packaging_jobs(id),
    error_code TEXT,
    FOREIGN KEY (lead_id, chat_id) REFERENCES canonical_leads(id, chat_id)
);

CREATE INDEX IF NOT EXISTS lead_forwarding_pending ON lead_forwarding (chat_id, first_observation)
    WHERE package_id IS NULL AND error_code IS NULL;

CREATE TABLE IF NOT EXISTS canonical_duplicate_outbox (
    message_id TEXT PRIMARY KEY REFERENCES whatsapp_messages(id)
);

COMMIT;
