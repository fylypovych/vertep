-- #539: intended conversation history, separate from transient CORE Text tasks.
CREATE TABLE ce6_conversation_scope (
    scope_digest TEXT PRIMARY KEY CHECK (scope_digest ~ '^[0-9a-f]{64}$'),
    next_sequence INTEGER NOT NULL DEFAULT 1 CHECK (next_sequence BETWEEN 1 AND 257)
);
CREATE TABLE ce6_conversation_message (
    scope_digest TEXT NOT NULL REFERENCES ce6_conversation_scope(scope_digest) ON DELETE CASCADE,
    sequence INTEGER NOT NULL CHECK (sequence BETWEEN 1 AND 256),
    speaker TEXT NOT NULL CHECK (speaker IN ('interlocutor', 'character')),
    delivery_id TEXT NOT NULL CHECK (delivery_id ~ '^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$'),
    body TEXT NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 4096),
    PRIMARY KEY (scope_digest, sequence),
    UNIQUE (scope_digest, speaker, delivery_id)
);

-- A redelivered source message must not be rerouted after character selection changes.
CREATE TABLE ce6_conversation_delivery (
    delivery_digest TEXT PRIMARY KEY CHECK (delivery_digest ~ '^[0-9a-f]{64}$'),
    scope_digest TEXT NOT NULL REFERENCES ce6_conversation_scope(scope_digest) ON DELETE CASCADE
);
