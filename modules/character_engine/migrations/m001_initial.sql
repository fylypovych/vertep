-- #539: synthetic Character Engine data. The Vertep migrator supplies
-- this module's search_path and ownership, not the application container.
CREATE TABLE ce_instance (
    scope_id UUID NOT NULL,
    instance_id UUID NOT NULL,
    character_ref TEXT NOT NULL CHECK (character_ref ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
    current_revision INTEGER NOT NULL DEFAULT 0 CHECK (current_revision BETWEEN 0 AND 500),
    budget_day DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (scope_id, instance_id)
);

CREATE TABLE ce_revision (
    scope_id UUID NOT NULL,
    instance_id UUID NOT NULL,
    revision INTEGER NOT NULL CHECK (revision BETWEEN 0 AND 500),
    parent_revision INTEGER,
    state JSONB NOT NULL CHECK (jsonb_typeof(state) = 'object'),
    origin TEXT NOT NULL CHECK (origin IN ('synthetic_seed','synthetic_event')),
    source_digest TEXT NOT NULL CHECK (source_digest ~ '^[0-9a-f]{64}$'),
    policy_version TEXT NOT NULL CHECK (length(policy_version) BETWEEN 1 AND 64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (scope_id, instance_id, revision),
    FOREIGN KEY (scope_id, instance_id) REFERENCES ce_instance (scope_id, instance_id) ON DELETE CASCADE,
    FOREIGN KEY (scope_id, instance_id, parent_revision) REFERENCES ce_revision (scope_id, instance_id, revision),
    CHECK ((revision = 0 AND parent_revision IS NULL AND origin = 'synthetic_seed') OR
           (revision > 0 AND parent_revision IS NOT NULL AND parent_revision = revision - 1 AND origin = 'synthetic_event'))
);

ALTER TABLE ce_instance ADD CONSTRAINT ce_instance_current_revision_fk
    FOREIGN KEY (scope_id, instance_id, current_revision)
    REFERENCES ce_revision (scope_id, instance_id, revision) DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE ce_receipt (
    scope_id UUID NOT NULL,
    instance_id UUID NOT NULL,
    event_id TEXT NOT NULL CHECK (event_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
    request_digest TEXT NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    revision INTEGER NOT NULL CHECK (revision BETWEEN 1 AND 500),
    changes JSONB NOT NULL CHECK (jsonb_typeof(changes) = 'array'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (scope_id, instance_id, event_id),
    UNIQUE (scope_id, instance_id, revision),
    FOREIGN KEY (scope_id, instance_id, revision) REFERENCES ce_revision (scope_id, instance_id, revision) ON DELETE CASCADE
);

CREATE TABLE ce_trait_budget (
    scope_id UUID NOT NULL,
    instance_id UUID NOT NULL,
    day_utc DATE NOT NULL,
    trait_key TEXT NOT NULL CHECK (trait_key ~ '^[a-z][a-z0-9_]{0,31}$'),
    spent NUMERIC(8,4) NOT NULL CHECK (spent >= 0 AND spent <= 3),
    PRIMARY KEY (scope_id, instance_id, day_utc, trait_key),
    FOREIGN KEY (scope_id, instance_id) REFERENCES ce_instance (scope_id, instance_id) ON DELETE CASCADE
);
