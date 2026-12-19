-- CE1 portable package envelope and durable receipts for the scoped module API.
-- CORE/Characters IDs are references, not cross-schema foreign keys.
CREATE TABLE ce1_instance (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    timeline_id TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
    initialized BOOLEAN NOT NULL DEFAULT FALSE,
    package BYTEA,
    PRIMARY KEY (brand_id, character_id, timeline_id, instance_id, owner_id),
    UNIQUE (character_id, timeline_id),
    UNIQUE (instance_id),
    CHECK (package IS NULL OR octet_length(package) <= 16777216)
);
CREATE TABLE ce1_receipt (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    timeline_id TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    action TEXT NOT NULL,
    request_key TEXT NOT NULL,
    request_digest TEXT NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    response JSONB NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (brand_id, character_id, timeline_id, instance_id, owner_id, action, request_key)
);
CREATE TABLE ce1_conversation (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    timeline_id TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    channel_context TEXT NOT NULL,
    conversation_id UUID NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (brand_id, character_id, timeline_id, instance_id, owner_id, channel_context),
    FOREIGN KEY (brand_id, character_id, timeline_id, instance_id, owner_id)
        REFERENCES ce1_instance (brand_id, character_id, timeline_id, instance_id, owner_id) ON DELETE CASCADE
);

CREATE TABLE ce1_simulator_operation (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    timeline_id TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    operation_id UUID NOT NULL UNIQUE,
    action TEXT NOT NULL CHECK (action IN ('advance','configure_aging')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','completed','failed','cancelled')),
    command JSONB NOT NULL,
    result JSONB,
    PRIMARY KEY (brand_id, character_id, timeline_id, instance_id, owner_id, operation_id),
    FOREIGN KEY (brand_id, character_id, timeline_id, instance_id, owner_id)
        REFERENCES ce1_instance (brand_id, character_id, timeline_id, instance_id, owner_id) ON DELETE CASCADE
);
