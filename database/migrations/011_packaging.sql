BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS packaging_jobs (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    chat_id TEXT NOT NULL,
    campaign_id TEXT NOT NULL REFERENCES campaign_plans(campaign_id),
    lead_id TEXT NOT NULL,
    summary_job_id TEXT NOT NULL REFERENCES summary_jobs(id),
    drafting_job_id TEXT NOT NULL REFERENCES drafting_jobs(id),
    status TEXT NOT NULL CHECK (status IN ('waiting','packaged','blocked')),
    payload TEXT,
    outbound_message_id TEXT UNIQUE REFERENCES whatsapp_messages(id),
    error_code TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (chat_id, lead_id),
    CHECK ((status = 'packaged') = (outbound_message_id IS NOT NULL)),
    CHECK ((status = 'waiting') = (payload IS NULL))
);

CREATE INDEX IF NOT EXISTS packaging_jobs_waiting ON packaging_jobs (sequence) WHERE status = 'waiting';

COMMIT;
