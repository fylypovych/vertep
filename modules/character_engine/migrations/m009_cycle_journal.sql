-- CE5 local fictional simulation evidence; not execution of #506/LLM reflection.
CREATE TABLE ce5_cycle_journal (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('daily_consolidation', 'weekly_reflection')),
    period_key TEXT NOT NULL CHECK (length(period_key) BETWEEN 1 AND 22),
    source_request_id TEXT NOT NULL,
    draft_id TEXT NOT NULL,
    receipt JSONB NOT NULL CHECK (jsonb_typeof(receipt) = 'object'),
    PRIMARY KEY (brand_id,character_id,scope_digest,kind,period_key),
    FOREIGN KEY (brand_id,character_id,scope_digest,source_request_id)
        REFERENCES ce5_simulation_receipt (brand_id,character_id,scope_digest,request_id)
        ON DELETE CASCADE
);
