BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS json_fit_results (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    inbound_id TEXT NOT NULL UNIQUE REFERENCES whatsapp_messages(id),
    parent_inbound_id TEXT UNIQUE REFERENCES json_fit_results(inbound_id),
    root_inbound_id TEXT NOT NULL REFERENCES whatsapp_messages(id),
    status TEXT NOT NULL CHECK (status IN (
        'ready', 'needs_clarification', 'ignored', 'invalid_reference'
    )),
    request_json TEXT,
    user_message TEXT,
    CHECK ((status = 'ready' AND request_json IS NOT NULL) OR
           (status <> 'ready' AND request_json IS NULL)),
    CHECK ((status IN ('needs_clarification', 'invalid_reference') AND user_message IS NOT NULL) OR
           (status IN ('ready', 'ignored') AND user_message IS NULL))
);

CREATE INDEX IF NOT EXISTS json_fit_ready_stream
    ON json_fit_results (sequence) WHERE status = 'ready';

COMMIT;
