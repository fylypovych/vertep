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
