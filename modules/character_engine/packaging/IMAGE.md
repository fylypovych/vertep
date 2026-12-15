# Character Engine: локальна збірка образу-кандидата

Не змінює шлюз `packaging.check package`: образ-кандидат **не** є підписаним пакетом або дозволом на встановлення. Інструкція для окремого Linux-стенда з локальним Docker, не для production. Образ містить `module_app`, бібліотеки CE5 та перевірені залежності PostgreSQL. Без довіреного підтвердження доступу API CE5 не відкриває дані. Демосервер, seed ZIP, секрети, CORE, каталог і міграції до образу не входять.

1. Візьміть чистий checkout кандидата та довірений, уже завантажений локально образ Python 3.12 slim. Використовуйте повний OCI reference за digest з перевіреного джерела, не тег. Генератор контексту не звертається до Docker або мережі.
2. Окремо підготуйте wheelhouse на машині, де дозволена мережа, або візьміть такий самий набір із перевіреного кешу. У Docker збірка нічого не завантажує. Набір містить лише п’ять універсальних wheel з повністю зафіксованими версіями й SHA-256.

   ```bash
   python -m pip download --only-binary=:all: --require-hashes \
     -r modules/character_engine/packaging/runtime-requirements.txt --dest "$WHEELHOUSE"
   ```

   З кореня checkout на ізольованому стенді створіть новий контекст. Генератор звіряє точні імена й хеші wheel; інші файли з каталогу в TAR не потраплять.

   ```bash
   python -m modules.character_engine.packaging.image context \
     --base-image "$BASE_IMAGE" --source-revision "$SOURCE_REVISION" \
     --wheelhouse "$WHEELHOUSE" --output ce4-status-context.tar
   ```

   Команда друкує JSON із чотирма аргументами збірки: `BASE_IMAGE`, `SOURCE_REVISION`, `ADAPTER_SHA256`, `UI_SHA256`. Передайте їх без змін. TAR детермінований для тих самих байтів і не перезаписує існуючий файл.
3. Якщо дозволена локальна збірка на ізольованому стенді, перевірте що базовий digest уже наявний і вимкнено зовнішню мережу стенда (Docker не гарантує відсутності pull лише параметром `--network=none`):

   ```bash
   docker --host unix:///var/run/docker.sock image inspect "$BASE_IMAGE"
   docker --host unix:///var/run/docker.sock build --pull=false --network=none \
     --build-arg BASE_IMAGE="$BASE_IMAGE" \
     --build-arg SOURCE_REVISION="$SOURCE_REVISION" \
     --build-arg ADAPTER_SHA256="$ADAPTER_SHA256" --build-arg UI_SHA256="$UI_SHA256" \
     --tag character-engine-ce4-candidate:local - < ce4-status-context.tar
   ```

   Локальний тег або локальний image ID не є OCI RepoDigest. Не вдавайте, що тег можна підписати або використати в manifest. Не публікуйте образ заради цієї перевірки.
4. Якщо перевірений за походженням образ уже доступний **за точним repository@sha256:digest** у локальному Docker store, виконайте:

   ```bash
   python -m modules.character_engine.packaging.image preflight \
     --source-revision "$SOURCE_REVISION" --image "$CANDIDATE_IMAGE"
   ```

   Це лише читання локальної конфігурації образу: очікуються Linux, фіксований користувач `65532:65532`, порт `8080/tcp`, окремий entrypoint та мітки ревізії/контрольних сум. Образ не запускається, pull/push не виконуються. Мітки не є атестацією і не заміняють digest-перевірку, незалежну звірку файлів у контейнері з UI та manifest, підпис довіреного видавця або Worker/PG staging acceptance.
