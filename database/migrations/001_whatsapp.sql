BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS whatsapp_messages (
    id TEXT PRIMARY KEY,
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    chat_id TEXT NOT NULL,
    message_key TEXT NOT NULL,
    text TEXT NOT NULL,
    kind TEXT,
    inbound_id TEXT REFERENCES whatsapp_messages(id),
    provider_message_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (
        status IN ('queued', 'processing', 'completed', 'failed', 'uncertain')
    ),
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    available_at REAL NOT NULL,
    lease_until REAL,
    claim_token TEXT,
    last_outcome TEXT,
    error_code TEXT,
    UNIQUE (direction, chat_id, message_key)
);

CREATE INDEX IF NOT EXISTS whatsapp_messages_queue
    ON whatsapp_messages (direction, status, available_at, created_at);

CREATE INDEX IF NOT EXISTS whatsapp_messages_receipt
    ON whatsapp_messages (chat_id, provider_message_id)
    WHERE direction = 'outbound' AND provider_message_id IS NOT NULL;

COMMIT;
