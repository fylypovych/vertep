-- Deploy only after verifying the backup used to restore the previous runtime.
-- This block is atomic and repeatable if recording the migration fails afterwards.
DO $migration$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'registered_nodes'::regclass
            AND attname = 'role' AND NOT attisdropped
    ) THEN
        -- Universal enrollment starts empty; its grants have known admin provenance.
        -- Other old records may contain either inherited or manually granted rights.
        -- Refuse the migration instead of losing or reinterpreting ambiguous permissions.
        IF EXISTS (
            SELECT 1 FROM registered_nodes
            WHERE role <> 'worker' AND capabilities <> '[]'::jsonb
        ) THEN
            RAISE EXCEPTION 'Node registry migration requires administrator review of unproven grants; no data was changed';
        END IF;
        UPDATE registered_nodes
        SET runtime_status = CASE WHEN status = 'REVOKED' THEN runtime_status ELSE 'PENDING_SELF_TEST' END,
            self_test_capabilities = '[]'::jsonb,
            last_self_test_at = NULL;
        ALTER TABLE registered_nodes DROP COLUMN role;
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'node_registration_tokens'::regclass
            AND attname = 'role' AND NOT attisdropped
    ) THEN
        -- Historical offers cannot grant rights in this shape. Expire the
        -- non-universal ones while preserving valid universal offers and TTL.
        UPDATE node_registration_tokens SET expires_at = LEAST(expires_at, now())
        WHERE role <> 'worker';
        ALTER TABLE node_registration_tokens DROP COLUMN role;
    END IF;
END;
$migration$;
