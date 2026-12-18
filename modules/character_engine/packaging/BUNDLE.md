# CE4: локальний вхід для майбутнього підписання

Ця команда готує лише байти `{manifest,files}`, які перевіряє [CORE](../../../core/module/packages.py). Результат **не є пакетом для встановлення**; він не містить `signer` або `signature`. Чинний блокер `packaging.check package` не змінено. Команда не звертається до реєстру образів, GitHub, Worker чи ключів і не підтверджує походження/готовність наданих артефактів.

Готуйте вхід тільки після **окремого** підтвердження OCI digest, походження ревізії, версії CORE і контрольних сум UI та SQL. Вихідний manifest у репозиторії навмисно має незаповнені поля й не годиться як вхід. Заповнений manifest цього кандидата допускає лише `character_engine` schema 2.0, single-owner CPU, API v1 `/status`, порт 8080, підготовлений `index.html`, `m001_initial` та точну перевірену версію CORE (однакові min/max). Немає прав доступу до інших модулів, `secret_refs` чи Worker capabilities. Навігацію можна пропустити (`[]`) або оголосити лише власний пункт із `admin_only: true`, без зовнішнього маршруту. Це типовий профіль CE4. Профіль CE5 вмикається лише явним digest `--runtime-migration-sha256`, а для створення ще й файлом `--runtime-migration`; він вимагає рівно m001+m002 та додатковий GET-маршрут читання ревізії `/ce5/{instance}/revision`. Доступ відкривається лише після довіреної перевірки області. Цей профіль не заявляє реалізацію наскрізних ходів, зовнішніх задач або доступу до інших модулів. Щоб включити приватне сховище підтримки CE5, окремо надайте перевірений `--support-migration-sha256` і, при створенні, `--support-migration` для m003; порядок m001, m002, m003 є обов’язковим.

З кореня checkout; змінні мають містити **фактично перевірені** значення:

```bash
candidate=(--image "$CANDIDATE_IMAGE" --source-revision "$VERIFIED_REVISION"
           --core-version "$TESTED_CORE_VERSION" --ui-sha256 "$VERIFIED_UI_SHA256"
           --migration-sha256 "$VERIFIED_MIGRATION_SHA256")
python -m modules.character_engine.packaging.bundle_source create "${candidate[@]}" \
  --manifest candidate-manifest.json --ui "$CANDIDATE_INDEX_PATH" \
  --migration "$CANDIDATE_M001_PATH" --out candidate.ce4.unsigned.json
python -m modules.character_engine.packaging.bundle_source validate "${candidate[@]}" \
  --bundle candidate.ce4.unsigned.json
```

Команда створення не перезаписує файл. CE4 включає лише `index.html` та `migrations/m001_initial.sql`; явно кваліфікований CE5 додає `migrations/m002_ce5_turns.sql`. Digest UI має збігтися з байтами і `manifest.ui.files`; для SQL потрібен незалежно наданий digest, бо schema 2.0 міграції декларує за ID та версією, а не digest. Підписання, перевірка довіреного видавця, staging install/activate, Worker і backup/restore залишаються окремими умовами.


### Явний дозвіл на читання профілю Characters (#539)

Для сумісного CORE профіль CE5 можна кваліфікувати з `--character-profile`.
Він додає рівно `GET /characters/{brand_id}/{character_id}/profile` та єдиний дозвіл
`character_engine.characters.read`. Без прапорця дозвіл і маршрут відхиляються.
CORE має окремо погодити цей дозвіл для встановленого модуля; жодна загальна
залежність, модульний токен чи роль адміністратора не надають його автоматично.

For the private Text candidate, add `--dispatch-migration migrations/m004_ce5_dispatch.sql`
at build time and `--dispatch-migration-sha256` at build and validation time.
The manifest appends `m004_ce5_dispatch`, declares only the
`text_generation` capability (minimum `1.0`), and adds permission
`character_engine.text.private` after any profile-read permission.
CORE requires explicit approval for that permission. Only a READY Text
module and compatible Worker opted in with `VERTEP_PRIVATE_CHARACTER_OLLAMA`
can receive these requests. Set this only to a trusted local Ollama origin
without request-body logging. Keep the port private and use trusted TLS
across hosts. Private dispatch never falls back to the durable Jobs API.

For the optional downstream conversation store, also pass
`--session-migration migrations/m005_session_history.sql` at build time
and `--session-migration-sha256` at build and validation time.
Append `m005_session_history` to the migration list. This does not add
permissions or HTTP routes; the consumer must first verify the currently
authorized brand, character, interlocutor and context.

For the opt-in text-only Telegram bot, append `m006_bot_directory`, add
`character_engine.telegram.private` after the private Text permission and
supply `--bot-migration` plus `--bot-migration-sha256` for creation (digest
only for validation). CORE passes authenticated polling updates by a signed
request to the internal Engine route; it is not a public module API. The
generic service bot is unchanged. Before an operator connects a separate bot,
provision explicit enabled grants in the bot directory and their initial
CE5 snapshots. No default grant, auto-link by username, or auto-start exists.

CORE leaves the dedicated poller disabled by default. An operator can enable
it with `VERTEP_CHARACTER_BOT_POLLING=1` and an explicitly mounted
`VERTEP_CHARACTER_BOT_TOKEN_FILE`. The token must differ from the service
bot token; the poller does not alter webhooks, fall back to another bot or
open group chats. Use a single CORE polling owner and preserve its separate
numeric offset file between restarts.

For the two-mode build, append `m007_character_modes`, add the module route
`/mode`, and pass
`--mode-migration modules/character_engine/migrations/m007_character_modes.sql`
plus its `--mode-migration-sha256` for creation (digest only for validation).
One mode applies to the whole module (owner decision 18.12.2026): also append
`m012_engine_mode` with `--engine-mode-migration` and
`--engine-mode-migration-sha256`. The per-character table from m007 is kept
for restore only and is no longer read; the module starts in `simple`.
The route is authenticated through CORE, requires an admin with access to all
brands, and is unavailable to other modules or Telegram participants. Read
with `GET`, then send `PUT {"mode":"advanced","expected_epoch":1}` with the
epoch you received. The module page offers the same choice. Switching modes does
not delete history or scoped memory and does not backfill paused simulation.

For the #506 build, pass `--unified-memory --characters-manifest modules/characters/manifest.yaml`
to both create and validate. This checks the paired candidate version, memory API,
migration and CORE compatibility, not the signature or installed state. Declare the API dependency
`characters_conversation_memory` at 1.0 and explicitly approve only
`character_engine.memory.unified` for the memory broker. The updated
Characters package (candidate 0.0.4.24) owns both approved canon and
dialogue-acquired items; it does not expose the private route through the
generic Gateway. An existing Engine-local development memory table is not
read or written by the bot in this profile. Nothing is migrated automatically.

For the optional advanced condition store append m008_character_condition
and provide --condition-migration plus --condition-migration-sha256 for
creation (digest only for validation). This adds no capability or permission.
An operator-provisioned scope is required before any values appear, and the
runtime leaves a missing condition profile unset.

For the optional fictional simulation journal append m009_cycle_journal and
provide --cycle-migration plus --cycle-migration-sha256 for creation (digest
only for validation). It depends on the advanced storage profile; it adds no
memory permission and never accesses #506 outside an authorized turn.

For the optional owner-controlled goal store append m010_character_goals
and provide --goal-migration plus --goal-migration-sha256 for creation
(digest only for validation). The model can refer to a bounded list of
scoped active goals in advanced mode, but cannot create or modify them.

For explicit reflection append m011_character_reflection and supply
--reflection-migration plus --reflection-migration-sha256 at build time
(digest only at validation). This profile requires unified #506 and the
advanced storage profile. A private /reflect command in advanced mode
is the only supported trigger. It reads a bounded seven-day window of
non-revoked acquired memories from the currently authorized dialogue.
It does not grant background access, read the raw transcript, or write
to canon. Its model reply remains ephemeral in the reflection ledger;
the ledger stores integrity and evidence metadata only.
