-- #525/#539: pre-provisioned private Telegram grants and a scoped selection.
CREATE TABLE ce6_telegram_grant (
    bot_scope TEXT NOT NULL CHECK (bot_scope ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$'),
    sender_id BIGINT NOT NULL CHECK (sender_id BETWEEN 1 AND 9007199254740991),
    alias TEXT NOT NULL CHECK (alias ~ '^[a-z0-9][a-z0-9_-]{0,31}$'),
    brand_id TEXT NOT NULL CHECK (brand_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$'),
    character_id TEXT NOT NULL CHECK (character_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$'),
    context_id TEXT NOT NULL CHECK (context_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$'),
    instance_id TEXT NOT NULL CHECK (instance_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$'),
    interlocutor_id TEXT NOT NULL CHECK (interlocutor_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$'),
    model_id TEXT NOT NULL CHECK (model_id ~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$'),
    policy_revision BIGINT NOT NULL CHECK (policy_revision >= 0),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (bot_scope, sender_id, alias),
    UNIQUE (bot_scope, sender_id, brand_id, character_id, context_id)
);
CREATE TABLE ce6_telegram_selection (
    bot_scope TEXT NOT NULL,
    sender_id BIGINT NOT NULL,
    alias TEXT NOT NULL,
    PRIMARY KEY (bot_scope, sender_id),
    FOREIGN KEY (bot_scope, sender_id, alias)
        REFERENCES ce6_telegram_grant (bot_scope, sender_id, alias) ON DELETE CASCADE
);
