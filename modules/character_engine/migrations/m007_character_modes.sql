-- #539: one engine, two server-owned modes, keyed by brand and character.
CREATE TABLE ce6_character_mode (
    brand_id TEXT NOT NULL CHECK (brand_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$'),
    character_id TEXT NOT NULL CHECK (character_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$'),
    mode TEXT NOT NULL DEFAULT 'simple' CHECK (mode IN ('simple','advanced')),
    epoch BIGINT NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    advanced_since TIMESTAMPTZ,
    PRIMARY KEY (brand_id, character_id),
    CHECK ((mode = 'advanced') = (advanced_since IS NOT NULL)),
    CHECK (advanced_since IS NULL OR isfinite(advanced_since))
);
ALTER TABLE ce5_simulation ADD COLUMN mode_epoch BIGINT NOT NULL DEFAULT 0 CHECK (mode_epoch >= 0);
