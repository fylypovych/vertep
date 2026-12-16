-- #539: CE5 synthetic turn persistence. The module migrator sets search_path.
CREATE TABLE ce5_snapshot (
    brand_id TEXT NOT NULL CHECK (brand_id ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$'),
    character_id TEXT NOT NULL CHECK (character_id ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$'),
    scope_digest TEXT NOT NULL CHECK (scope_digest ~ '^[0-9a-f]{64}$'),
    instance_id TEXT NOT NULL CHECK (char_length(instance_id) BETWEEN 1 AND 160),
    timeline_id TEXT NOT NULL CHECK (char_length(timeline_id) BETWEEN 1 AND 160),
    principal_id TEXT NOT NULL CHECK (char_length(principal_id) BETWEEN 1 AND 160),
    actor_id TEXT NOT NULL CHECK (char_length(actor_id) BETWEEN 1 AND 160),
    revision BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
    policy_revision BIGINT NOT NULL CHECK (policy_revision >= 0),
    state JSONB NOT NULL CHECK (
        jsonb_typeof(state) = 'object'
        AND state ?& ARRAY['traits','values','preferences','relationships','applied_events']
        AND (state - ARRAY['traits','values','preferences','relationships','applied_events']) = '{}'::jsonb
        AND jsonb_typeof(state->'traits') = 'object'
        AND jsonb_typeof(state->'values') = 'object'
        AND jsonb_typeof(state->'preferences') = 'object'
        AND jsonb_typeof(state->'relationships') = 'object'
        AND jsonb_typeof(state->'applied_events') = 'array'
    ),
    spent JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (
        jsonb_typeof(spent) = 'object'
        AND (spent - ARRAY['trait','value','preference','relationship']) = '{}'::jsonb
    ),
    budget_day_utc DATE NOT NULL CHECK (isfinite(budget_day_utc)),
    PRIMARY KEY (brand_id, character_id, scope_digest),
    UNIQUE (brand_id, character_id, instance_id, timeline_id, principal_id, actor_id)
);

CREATE TABLE ce5_turn_receipt (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    operation_id TEXT NOT NULL CHECK (operation_id ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$'),
    expected_revision BIGINT NOT NULL CHECK (expected_revision >= 0),
    result_revision BIGINT NOT NULL CHECK (result_revision > 0),
    policy_revision BIGINT NOT NULL CHECK (policy_revision >= 0),
    budget_day_utc DATE NOT NULL CHECK (isfinite(budget_day_utc)),
    request_digest TEXT NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    result_digest TEXT NOT NULL CHECK (result_digest ~ '^[0-9a-f]{64}$'),
    committed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (brand_id, character_id, scope_digest, operation_id),
    UNIQUE (brand_id, character_id, scope_digest, result_revision),
    FOREIGN KEY (brand_id, character_id, scope_digest)
        REFERENCES ce5_snapshot (brand_id, character_id, scope_digest) ON DELETE CASCADE,
    CHECK (result_revision::numeric = expected_revision::numeric + 1)
);
