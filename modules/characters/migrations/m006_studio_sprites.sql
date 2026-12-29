-- Virtual Studio sprites are kept apart from reference images: they never reach generation.
ALTER TABLE character_references ADD COLUMN IF NOT EXISTS purpose TEXT NOT NULL DEFAULT 'reference';
