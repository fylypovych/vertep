-- CE5 goals are owner-controlled domain state, not inferred LLM output.
CREATE TABLE ce5_goal (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    goal_id TEXT NOT NULL CHECK (goal_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$'),
    revision BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
    title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 160),
    horizon TEXT NOT NULL CHECK (horizon IN ('short', 'long')),
    priority INTEGER NOT NULL CHECK (priority BETWEEN 0 AND 100),
    deadline TIMESTAMPTZ CHECK (isfinite(deadline)),
    progress INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'abandoned')),
    CHECK ((status = 'completed') = (progress = 100)),
    PRIMARY KEY (brand_id,character_id,scope_digest,goal_id),
    FOREIGN KEY (brand_id,character_id,scope_digest)
        REFERENCES ce5_snapshot (brand_id,character_id,scope_digest) ON DELETE CASCADE
);
