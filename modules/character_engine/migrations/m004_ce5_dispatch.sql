-- #539: permanently reserve one dispatch per scoped operation, before POST.
CREATE TABLE ce5_dispatch_claim (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    operation_id TEXT NOT NULL CHECK (operation_id ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$'),
    expected_revision BIGINT NOT NULL CHECK (expected_revision >= 0),
    expected_policy_revision BIGINT NOT NULL CHECK (expected_policy_revision >= 0),
    request_digest TEXT NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    deadline TIMESTAMPTZ NOT NULL CHECK (isfinite(deadline)),
    claimed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (brand_id, character_id, scope_digest, operation_id),
    FOREIGN KEY (brand_id, character_id, scope_digest)
        REFERENCES ce5_snapshot (brand_id, character_id, scope_digest) ON DELETE CASCADE
);
