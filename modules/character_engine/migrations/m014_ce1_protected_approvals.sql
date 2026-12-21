-- A protected change is staged separately and bound to the exact CE1 instance revision.
CREATE TABLE ce1_protected_approval (
    brand_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    timeline_id TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    approval_id UUID PRIMARY KEY,
    base_revision BIGINT NOT NULL CHECK (base_revision >= 0),
    proposed_delta JSONB NOT NULL CHECK (jsonb_typeof(proposed_delta) = 'object'),
    proposed_by TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL CHECK (isfinite(expires_at)),
    approved_by TEXT,
    approved_at TIMESTAMPTZ,
    CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
    FOREIGN KEY (brand_id,character_id,timeline_id,instance_id,owner_id)
        REFERENCES ce1_instance (brand_id,character_id,timeline_id,instance_id,owner_id) ON DELETE CASCADE
);
