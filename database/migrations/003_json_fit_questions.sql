BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS json_fit_questions (
    inbound_id TEXT PRIMARY KEY REFERENCES json_fit_results(inbound_id),
    question TEXT NOT NULL
);

COMMIT;
