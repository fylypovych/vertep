-- #506 retains ownership: acquired dialogue memory is not a second Engine store.
CREATE TABLE character_conversation_memory (
    character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    owner_brand_id TEXT NOT NULL,
    conversation_digest TEXT NOT NULL CHECK (conversation_digest ~ '^[0-9a-f]{64}$'),
    item_id TEXT NOT NULL CHECK (item_id ~ '^[0-9a-f]{64}$'),
    body TEXT NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 4096),
    source_kind TEXT NOT NULL DEFAULT 'conversation' CHECK (source_kind = 'conversation'),
    occurred_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    PRIMARY KEY (character_id, owner_brand_id, conversation_digest, item_id)
);
CREATE INDEX character_conversation_memory_recent ON character_conversation_memory
    (character_id, owner_brand_id, conversation_digest, occurred_at DESC)
    WHERE revoked_at IS NULL;
