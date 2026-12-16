# CE4 (#539): preflight і приймання окремого модуля Vertep

**Поточний стан:** CE4 є локальним Python/SQLite демо, не встановлюваним модулем. Функціональний опис: [CE4 README](../README.md). Цей документ не дає дозволу підписувати, встановлювати, будувати/публікувати образи, запускати live-тести або видаляти дані. Усі наведені нижче стендові кроки потребують окремого дозволу й окремої одноразової інсталяції лише із синтетикою.

## Не плутати три артефакти

| Артефакт | Перевірка | Що дозволено |
| --- | --- | --- |
| `ce4-lab-seed.zip` | `vertep.ce4.lab-seed.v1`, рівно `manifest.json` та `personality.json`, SHA-256 payload; без підпису й без ID персонажа | Лише імпорт числового seed у явно запущене локальне демо. ID тестового персонажа вводить оператор, це непрозоре посилання, а не підтвердження з Characters і не створення профілю. |
| Майбутній `package.json` і `package.json.sha256` | Manifest 2.x; Ed25519 з довіреним publisher/key ID; образ закріплений digest, міграції та UI підписані за контрактом | Лише штатний lifecycle окремого модуля після сумісності та погоджень. Source manifest/preflight не є підписом або дистрибутивом. Відсутній або непідтримуваний runtime не обходити. |
| Майбутній `vertep-module-archive/1` | Незашифрований tar із manifest/підписаним package, інвентарем SHA-256 та даними лише цього модуля; читання лише адміністратором | Окремий export/restore даних для lifecycle. Не seed ZIP і не зашифрований системний backup; не розповсюджувати як пакет персонажа. |

Синтетичний fixture походить із [генератора](../seed_fixture.py): довіра 98.0000, межі 95.0000–100.0000, `protected: true`, без діалогів/матеріалів Арії, вкладень, реальних профілів і секретів. Усі fixture дані написані для тесту. Мітка `source: synthetic` та digest не доводять автора або право використання для довільного файлу. Демонстраційні архіви CE1/CE6 не є fixture CE4.

## Локальний offline preflight

З кореня feature checkout із Python, без мережі, registry, контейнерів і БД:

```bash
python -m modules.character_engine.packaging.check check
python -m modules.character_engine.packaging.check package
```

Перша команда має підтвердити локальний guard саме для containerless CE4; друга має завершитися кодом **2** без створення артефакту. Код 0 у `check` **не** означає приймання модуля. Окремо згенерувати fixture у пам’яті й перевірити fingerprint:

```bash
python -c "from hashlib import sha256; from modules.character_engine.seed_fixture import build_fixture; from modules.character_engine.package import load_seed; d=build_fixture(); print(len(d), sha256(d).hexdigest()); print(load_seed(d)['traits']['trust'])"
```

Очікується 476 байтів, SHA-256 `875d139340b8d1a6e0498121ac2fb54f200b25e947d00214b27289140622197c` і наведені вище значення `trust`. Ця перевірка нічого не записує в Characters, SQLite або PostgreSQL.

## Стендове приймання: після появи окремого runtime

Усі рядки нижче для **Character Engine** мають статус **NOT RUN**. Поки немає підтверджених deployment-образу, підписаного пакета, запуску через Gateway і виконання підготовлених міграцій на стенді, проходження локального preflight не змінює цей статус. Канони: [Module Contract §§9–18](../../../docs/architecture/contracts/module_contract.md), [release правила](../../../docs/agent-rules/release.md), [Backup / Restore](../../../docs/backup-restore.md).

| Крок | Дії й критерій приймання |
| --- | --- |
| 0. Ізоляція | Звірити окремі інсталяційний root, БД, Worker, registry/trust, archive і backup сховища. Не підключати production DSN, share, акаунти, registry write credentials, backup keys чи зовнішні integrations. Дозволені тільки тестові ідентичності й локальні синтетичні sentinels. Перевірити, що даних чи ключів Арії немає. |
| 1. Кандидат і підпис | Зафіксувати commit, версії CORE/модуля, digest OCI-образу, hash `package.json`, publisher/key ID, список міграцій/UI та declared dependencies/permissions. Підписати лише staging-кандидат затвердженим окремим ключем, не виводити приватний ключ у команди, журнал чи evidence. Штатна незалежна перевірка має приймати справжній bundle та відхиляти seed ZIP, unsigned package, невідомий signer, змінені байти, digest mismatch і несумісний CORE **до** зміни конфігурації чи даних. |
| 2. Install → activate | Використовувати штатний адміністративний lifecycle: `install` залишає `INSTALLED`, без маршруту, токенів або dispatch; після явного погодження permissions, placement, міграцій і позитивного self-test конкретної версії дозволений `ACTIVE/READY`. Негативні контроли: missing dependency, відсутнє погодження або failed self-test не дають READY. Перевірити, що base UI/API і jobs не ламаються, якщо модуля немає, він вимкнений або failed. |
| 3. Межі даних і доступу | Звірити owner-мітку схеми/ролі `mod_<id>` і підписані migrations з обліком у `_vertep_migrations`; роль пише лише у своїй схемі, без CREATE в `public` і без читання/запису чужих схем, не адміністратор. Для Gateway перевірити доступ лише до declared API та належного бренду/actor; розділити два дозволені тестові контексти й відхилити перехресні читання. Characters лишається джерелом identity/canon, жодних записів Engine в його таблиці. |
| 4. Update → rollback | Зберегти синтетичний запис CE4, ревізію, квитанцію події, стан UTC-бюджету, контрольні конфіг/файл і sentinel в іншій схемі. Через підтверджений lifecycle перевірити чисту міграцію, несумісну/невдалу міграцію, відкат до підписаної попередньої версії та попереднього snapshot; після відкату мають збігатися стан, ревізія й журнал саме на межі snapshot, сторонній sentinel незмінний. Перервану фазу перевірити через повторний запуск lifecycle: вірний стан без хибного READY та повторного застосування. |
| 5. Backup / export → restore | Окремо створити й фактично відновити зашифрований системний backup у disposable середовищі за чинним runbook, включно з post-restore health і fencing старих leases. Для архіву модуля перевірити інвентар/checksums і реальне контрольне відновлення у `vtmp_verify_<random>`, звірити записи/ревізії/квитанції й config/files. Після import через штатний archive restore очікувати `INSTALLED`, не автоматичний `ACTIVE`. В архіві модуля немає платформи secrets, пароля DB-ролі або сторонніх схем. Непридатний або змінений архів має відхилятися без перезапису даних. Перезапуск з локальним SQLite не вважати restore. |
| 6. Deactivate → uninstall | Нові dispatch, API, UI, токени і доступ до secrets закриті, задачі коректно завершуються або lease відкликається; активна залежність має заблокувати lifecycle. Після окремо підтвердженого uninstall у disposable інсталяції перевірити правило «спочатку перевірений архів, потім видалення»; за збою модуль лишається `INACTIVE` і дані цілі. Успіх прибирає тільки ресурси Engine, лишає `UNINSTALLED` після restart; застарілий heartbeat не рекламує READY. Інші модулі, схеми, файли, backups і реєстр Characters залишаються незмінними. Перевірений архів не видаляти. |

**Запис доказів:** exact SHA checkout і digest кандидата, версії CORE/модуля, ізольований стенд і UTC, ID операції/архіву, sanitized результат для кожного рядка, очікуване/фактичне та `PASS` / `FAIL` / `BLOCKED`. Не включати DSN, ключі, токени, приватні payload, повний backup або архів із записами. Заглушка, перевірка вихідного JSON і наявність UI не доводять підпис, установлення, backup або restore.
