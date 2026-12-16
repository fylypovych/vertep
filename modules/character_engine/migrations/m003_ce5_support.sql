-- #539: Scope-owned memory and simulation. The module migrator sets search_path.
CREATE TABLE ce5_memory (
    brand_id TEXT NOT NULL, character_id TEXT NOT NULL, scope_digest TEXT NOT NULL,
    memory_id TEXT NOT NULL CHECK (char_length(memory_id) BETWEEN 1 AND 160),
    occurred_at TIMESTAMPTZ NOT NULL CHECK (isfinite(occurred_at)),
    metadata JSONB NOT NULL CHECK (jsonb_typeof(metadata) = 'object'
        AND jsonb_typeof(metadata->'provenance') = 'array'
        AND jsonb_array_length(metadata->'provenance') BETWEEN 1 AND 64),
    body TEXT NOT NULL CHECK (char_length(body) <= 8192),
    PRIMARY KEY (brand_id,character_id,scope_digest,memory_id),
    FOREIGN KEY (brand_id,character_id,scope_digest)
        REFERENCES ce5_snapshot (brand_id,character_id,scope_digest) ON DELETE CASCADE
);
CREATE INDEX ce5_memory_recent ON ce5_memory
    (brand_id,character_id,scope_digest,occurred_at DESC,memory_id COLLATE "C");

CREATE TABLE ce5_memory_revocation (
    brand_id TEXT NOT NULL, character_id TEXT NOT NULL, scope_digest TEXT NOT NULL,
    source_id TEXT NOT NULL CHECK (char_length(source_id) BETWEEN 1 AND 160),
    -- An empty version revokes all versions.
    source_version TEXT NOT NULL CHECK (char_length(source_version) <= 160),
    PRIMARY KEY (brand_id,character_id,scope_digest,source_id,source_version),
    FOREIGN KEY (brand_id,character_id,scope_digest)
        REFERENCES ce5_snapshot (brand_id,character_id,scope_digest) ON DELETE CASCADE
);

CREATE TABLE ce5_simulation (
    brand_id TEXT NOT NULL, character_id TEXT NOT NULL, scope_digest TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
    initial_checkpoint JSONB NOT NULL CHECK (jsonb_typeof(initial_checkpoint) = 'object'),
    checkpoint JSONB NOT NULL CHECK (jsonb_typeof(checkpoint) = 'object'),
    pending JSONB CHECK (pending IS NULL OR jsonb_typeof(pending) = 'object'),
    PRIMARY KEY (brand_id,character_id,scope_digest),
    FOREIGN KEY (brand_id,character_id,scope_digest)
        REFERENCES ce5_snapshot (brand_id,character_id,scope_digest) ON DELETE CASCADE
);

CREATE TABLE ce5_simulation_receipt (
    brand_id TEXT NOT NULL, character_id TEXT NOT NULL, scope_digest TEXT NOT NULL,
    request_id TEXT NOT NULL CHECK (char_length(request_id) BETWEEN 1 AND 160),
    base_revision BIGINT NOT NULL CHECK (base_revision >= 0),
    result_revision BIGINT NOT NULL CHECK (result_revision::numeric BETWEEN base_revision::numeric
        AND base_revision::numeric + 1),
    request JSONB NOT NULL CHECK (jsonb_typeof(request) = 'object'),
    receipt JSONB NOT NULL CHECK (jsonb_typeof(receipt) = 'object'),
    PRIMARY KEY (brand_id,character_id,scope_digest,request_id),
    FOREIGN KEY (brand_id,character_id,scope_digest)
        REFERENCES ce5_simulation (brand_id,character_id,scope_digest) ON DELETE CASCADE
);
CREATE UNIQUE INDEX ce5_simulation_revision ON ce5_simulation_receipt
    (brand_id,character_id,scope_digest,result_revision) WHERE result_revision > base_revision;
