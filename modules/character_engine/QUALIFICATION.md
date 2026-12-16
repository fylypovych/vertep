# Character Engine qualification (#539)

Use an isolated test database and synthetic characters. The engine is optional
and the default mode is simple. Test both modes explicitly; switch using
the mode endpoint's current epoch, and check that changing mode neither
deletes memory nor backfills paused state.

## Local verification already reproducible

- The signed lifecycle test installs and activates the Characters and Character
  Engine packages in an isolated ModuleLifecycle using a disposable Ed25519
  signer. The image digest is a fixture. It checks the database migrations
  and restores exported data into fresh PostgreSQL schemas.
- The private Text and bot tests exercise scoped auth and copied Telegram-style
  payloads without reaching Telegram. They check durable replay fencing,
  separate histories and source-specific #506 memory. Prompt generation tests
  with a fake response do not count as real model acceptance.
- Run the PostgreSQL tests with VERTEP_CE5_DISPATCH_POSTGRES=1,
  VERTEP_CE5_SUPPORT_POSTGRES=1, and the repository's disposable
  VERTEP_TEST_DATABASE_URL fixture or PostgreSQL binaries. Never point
  these tests at a shared or production database.

## Compatibility with Vertep 0.0.5.71

Integration baseline: CORE `874cfac0bb8541300a01ed5df2e2a14428e048d0`
and feature `dc759669734c5ad13573614b2c518e12dd3f632e`. The API route
snapshot preserves both sets of routes, including the Production board,
Grafana link, profile avatar and private Character Engine routes.
The targeted Python suite (including disposable PostgreSQL and Production
board) reported 223 passed and 3 opt-in checks skipped. The Angular build
and both Chromium mode tests with mocked API responses passed.

These results qualify source integration only. The stock .71 Characters
package is 0.0.4.23; the unified #506 profile requires the Characters
0.0.4.24 candidate and its `m004_conversation_memory` migration. Build
and sign the actual artifacts for the integrated revision and qualify
them on an isolated staging install before declaring deployment compatible.
Keep the source manifest non-installable until packaging requirements
have been met. No live Telegram or production deployment was tested.

## Gates for a full staging sign-off

1. Build the actual worker and module images from the same commit, verify
   their digests, and install packages on an isolated Worker/Supervisor with
   a test trust root. Check mount access, assignments, READY state, restarts,
   dependency loss, rollback, restore, and that CORE still works without
   Engine. Signing a fixture image reference is not this gate.
2. Connect a pinned real Ollama to the private Text Worker with no external
   fallback. Ingest a synthetic message and verify the actual provider
   returns a schema-valid answer, then verify the committed reply and state.
   Check timeout, rejection of malformed model output, and no prompt/answer
   in durable CORE Jobs, backups or diagnostic logs.
3. For live Telegram, use a separately authorized test bot with a private test
   account only. The dedicated poller is disabled by default; do not reuse the
   service bot. Provision directory grants and initial CE5 snapshots. Check
   character switching, denial for unauthorized users/groups, replay after
   restart, and reply delivery into the same private conversation.
4. The mode-aware condition store is an opt-in migration. Its controls accept
   only trusted, scoped indicator configuration and impulses, not model
   output; an absent configuration must not invent emotional or physical
   values. The cycle journal records the fictional simulation intervals
   that belong to a due period. It does not derive facts from chat or
   publish them to #506. Semantic reflection/consolidation would need a
   separately authorized evidence window, not the live per-message grant.

## Real private Text smoke

The optional real-provider test was exercised with official Ollama 0.11.4
(amd64 archive SHA-256 a388afb2ccf4e61a3d0de88f0d0600e9e1d67e56bbc9a011ee287f62780bee33)
and the smollm2:135m manifest
sha256:9077fe9d2ae1a4a41a868836b56b8163731a8fe16621397028c2c76f838c6907.
Use a disposable, loopback-only model server. Set
VERTEP_TEST_REAL_PRIVATE_OLLAMA to its loopback origin and run
tests/test_character_engine_private_text.py. The test drives CORE claim/result
and one-time response retrieval with test identity/store fixtures, executes
the real Worker Ollama adapter, and validates the reply with the Engine
decoder. The fixture test is still the default. Neither test launches or
contacts Telegram. This smoke does not qualify a production deployment,
container rollout, a different model, or an end-to-end live bot.
