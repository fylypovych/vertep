# CE4: локальний вхід для майбутнього підписання

Ця команда готує лише байти `{manifest,files}`, які перевіряє [CORE](../../../core/module/packages.py). Результат **не є пакетом для встановлення**; він не містить `signer` або `signature`. Чинний блокер `packaging.check package` не змінено. Команда не звертається до реєстру образів, GitHub, Worker чи ключів і не підтверджує походження/готовність наданих артефактів.

Готуйте вхід тільки після **окремого** підтвердження OCI digest, походження ревізії, версії CORE і контрольних сум UI та SQL. Вихідний manifest у репозиторії навмисно має незаповнені поля й не годиться як вхід. Заповнений manifest цього кандидата допускає лише `character_engine` schema 2.0, single-owner CPU, API v1 `/status`, порт 8080, підготовлений `index.html`, `m001_initial` та точну перевірену версію CORE (однакові min/max). Немає прав доступу до інших модулів, `secret_refs` чи Worker capabilities. Навігацію можна пропустити (`[]`) або оголосити лише власний пункт із `admin_only: true`, без зовнішнього маршруту. CE5 SQL `m002_ce5_turns` тут навмисно не приймається: цей кандидат тільки CE4.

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

Команда створення не перезаписує файл. Вона включає лише два файли з фіксованими іменами: `index.html` та `migrations/m001_initial.sql`. Digest UI має збігтися з байтами і `manifest.ui.files`; для SQL потрібен незалежно наданий digest, бо schema 2.0 міграції декларує за ID та версією, а не digest. Підписання, перевірка довіреного видавця, staging install/activate, Worker і backup/restore залишаються окремими умовами.
