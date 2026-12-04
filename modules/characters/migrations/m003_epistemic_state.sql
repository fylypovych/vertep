-- Characters module migration m003_epistemic_state (version 0.0.4.22, #575 D1)
-- What the character itself knows about a knowledge item, separate from the
-- item's in-world truth (truth_status): knows / suspects / believes_false / unaware / conceals.

ALTER TABLE character_knowledge_items
    ADD COLUMN IF NOT EXISTS epistemic_state TEXT NOT NULL DEFAULT 'knows';
