CREATE SCHEMA IF NOT EXISTS chat;

CREATE TABLE IF NOT EXISTS chat.conversations (
    id uuid PRIMARY KEY,
    token_digest text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS chat.messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES chat.conversations (id),
    request_id uuid,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    text text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (conversation_id, request_id)
);

CREATE INDEX IF NOT EXISTS chat_messages_conversation_idx ON chat.messages (conversation_id, id);

ALTER TABLE chat.messages ADD COLUMN IF NOT EXISTS search_strategy text NOT NULL DEFAULT 'cascade'
    CHECK (search_strategy IN ('cascade', 'parallel'));

CREATE TABLE IF NOT EXISTS chat.attachments (
    id uuid PRIMARY KEY,
    message_id bigint NOT NULL REFERENCES chat.messages (id),
    kind text NOT NULL CHECK (kind IN ('image', 'audio')),
    filename text NOT NULL,
    storage_name text NOT NULL UNIQUE,
    media_type text NOT NULL,
    size_bytes bigint NOT NULL CHECK (size_bytes > 0),
    UNIQUE (message_id, kind)
);

CREATE TABLE IF NOT EXISTS chat.search_runs (
    message_id bigint PRIMARY KEY REFERENCES chat.messages (id),
    answer_message_id bigint UNIQUE REFERENCES chat.messages (id),
    status text NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    transcript text,
    route text CHECK (route IN ('search', 'direct_reply', 'clarify')),
    catalog_job_id bigint,
    sources jsonb NOT NULL DEFAULT '[]',
    error text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
