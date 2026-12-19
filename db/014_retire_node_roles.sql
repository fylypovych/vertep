-- Additive: the previous CORE keeps working on this schema during a rolling update, so the
-- unused role columns stay until a later release. The new CORE neither reads nor writes them.
-- This block is atomic and repeatable if recording the migration fails afterwards.
DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'registered_nodes'::regclass
            AND attname = 'capabilities_managed' AND NOT attisdropped
    ) THEN
        -- Owner decision 19.12.2026: a node gets the rights of its modules automatically.
        -- Universal enrollment started empty, so its grants are the administrator's choice and
        -- stay final; rights of other nodes came from their role: kept, then follow the modules.
        ALTER TABLE registered_nodes ADD COLUMN capabilities_managed BOOLEAN NOT NULL DEFAULT false;
        UPDATE registered_nodes
        SET capabilities_managed = (role = 'worker' AND capabilities <> '[]'::jsonb),
            runtime_status = CASE WHEN status = 'REVOKED' THEN runtime_status ELSE 'PENDING_SELF_TEST' END,
            self_test_capabilities = '[]'::jsonb,
            last_self_test_at = NULL;
        ALTER TABLE registered_nodes ALTER COLUMN role SET DEFAULT 'worker';

        -- Historical offers cannot grant rights any more. Expire the
        -- non-universal ones while preserving valid universal offers and TTL.
        UPDATE node_registration_tokens SET expires_at = LEAST(expires_at, now())
        WHERE role <> 'worker';
        ALTER TABLE node_registration_tokens ALTER COLUMN role SET DEFAULT 'worker';
    END IF;
END;
$migration$;
