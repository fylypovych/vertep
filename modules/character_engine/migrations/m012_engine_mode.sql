-- Owner decision 18.12.2026: one Character Engine mode for the whole module.
-- ce6_character_mode is kept for restore/history only and is no longer read.
CREATE TABLE ce6_engine_mode (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    mode TEXT NOT NULL DEFAULT 'simple' CHECK (mode IN ('simple','advanced')),
    epoch BIGINT NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    advanced_since TIMESTAMPTZ,
    CHECK ((mode = 'advanced') = (advanced_since IS NOT NULL)),
    CHECK (advanced_since IS NULL OR isfinite(advanced_since))
);
-- Start in simple mode above every per-character epoch, so stored simulation and
-- condition epochs rebase once instead of matching a stale per-character value.
INSERT INTO ce6_engine_mode(epoch) SELECT COALESCE(MAX(epoch), 0) + 1 FROM ce6_character_mode;
