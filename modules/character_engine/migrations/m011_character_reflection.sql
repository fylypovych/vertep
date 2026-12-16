-- A completion marker only. No synthesis, evidence, prompt, source IDs, or state.
CREATE TABLE ce6_reflection_receipt (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    committed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (brand_id, character_id, scope_digest, operation_id),
    FOREIGN KEY (brand_id, character_id, scope_digest, operation_id)
        REFERENCES ce5_dispatch_claim (brand_id, character_id, scope_digest, operation_id)
        ON DELETE CASCADE
);
