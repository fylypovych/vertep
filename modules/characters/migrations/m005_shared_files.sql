-- NULL marks legacy references still in the module's volume.
-- The logical filename remains stable for pinned jobs, independent of storage.
ALTER TABLE character_references ADD COLUMN IF NOT EXISTS storage_filename TEXT;
ALTER TABLE character_knowledge_sources ADD COLUMN IF NOT EXISTS shared_file BOOLEAN NOT NULL DEFAULT FALSE;
