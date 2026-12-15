-- CE5 transient character condition is separate from traits and canonical memory.
CREATE TABLE ce5_condition (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
    mode_epoch BIGINT NOT NULL CHECK (mode_epoch >= 0),
    as_of TIMESTAMPTZ NOT NULL CHECK (isfinite(as_of)),
    indicators JSONB NOT NULL CHECK (jsonb_typeof(indicators) = 'object'),
    PRIMARY KEY (brand_id,character_id,scope_digest),
    FOREIGN KEY (brand_id,character_id,scope_digest)
        REFERENCES ce5_snapshot (brand_id,character_id,scope_digest) ON DELETE CASCADE
);
