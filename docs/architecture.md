# Архітектура

> Статус: чинний | Аудиторія: розробник, оператор | Канон: [AGENTS.md](../AGENTS.md) §3, §14.

## Топологія

```text
Telegram / Web UI (web-v2)
        │ HTTPS / polling
        ▼
CORE ── PostgreSQL, Redis
 │  API │ Dispatcher │ Scheduler │ Node Registry │ Update Agent
 │ capability-driven task dispatch (claim/result, lease, heartbeat)
 ▼
Text Node (Ollama/LLM) │ GPU Node (ComfyUI) │ Voice Node (TTS)
Publisher Node (платформи) │ Backup Node │ Monitoring Node (Prometheus/Grafana/Loki)
```

- Web UI (#504) — окремий контейнер `web-ui` (nginx зі зібраною панеллю, `docker/web-ui/`). Proxy на 8443 спрямовує `/api/…` та інші шляхи CORE (`/jobs/<id>/files/…`, `/lab-lease/…`, `/metrics`, `/status`, `/docs`, `/admin`) у CORE, а решту — у `web-ui`. Панель — лише API-клієнт: стан, auth/RBAC, погодження й оркестрація залишаються в CORE. Зупинка, оновлення чи відкат `web-ui` не зупиняють CORE, Worker dispatch і фонові задачі; CORE-образ панелі більше не містить. Збірка повідомляє себе в `/ui-version.json` (version, commit, `api_major`); панель показує свою версію й SHA поруч із версією CORE і кожні 30 с повторно перевіряє `/api/status`: після перезапуску CORE з'єднання відновлюється без перезавантаження сторінки, а CORE з іншим `api_major` дає попередження про несумісність; `index.html` і `ui-version.json` не кешуються, хешовані bundle кешуються довго.
- Образи Application Modules (Characters, Monitoring, Brands, Storyboard, Publishing) release збирає першими й вшиває їхні `sha256` у CORE (`config/module-images.json`); bundled manifests запускають саме ці образи.
- Storyboard (#501, рішення власника 19.11.2026) — модуль без власної бази: розкадровки (версії, правки, погодження, генерація через Worker, бекап) залишаються в завданнях CORE; модуль читає їх через `GET /api/modules/self/storyboards[/<job>]` (лише з дозволом `storyboard.read`) і показує в межах брендів користувача, включно з матеріалом інших брендів з його персонажами. Відсутність модуля не впливає на розкадровки в завданнях. Бібліотека сценаріїв без завдання — окрема майбутня можливість.
- Роль визначає, що **встановити**; capability — що вузол **вміє**; диспетчер шукає за capability.
- Один Worker може нести кілька capabilities; один job розпаралелюється сценами між воркерами.
- Production-сервіси працюють у Docker-контейнерах. Сховища визначає [production Compose](../deploy/docker-compose.yml): PostgreSQL/Redis використовують named volumes `postgres-data` / `redis-data`; конфігурація, logs, storage і backups — bind mounts каталогів installation root; моделі й файли користувачів — у спільній теці `/vertep_share` (див. «Сховища і стійкість»). Compose project може додавати префікс до фактичних назв volumes. Контейнери замінюються, користувацькі дані зберігаються поза їхнім тимчасовим filesystem.

## Потоки (спрощено)

```text
Сценарій:   CORE → task(script) → Text Worker → result → SCRIPT_PENDING_APPROVAL → approve
Зображення: CORE → task(image) → GPU Worker (ComfyUI prompt/history/view) → artifact → approval
Голос:      CORE → task(tts) → Voice Worker → перевірений audio-artifact
Монтаж:     CORE → task(assembly) → CPU-capable Worker (FFmpeg) → verified artifact → VIDEO_PENDING_APPROVAL
Публікація: approve → task(publish) → Publisher Worker → receipt (remote ID/URL)
```

- CORE ніколи не виконує генерацію напряму (див. `core-generation-gate.md`, [AGENTS.md](../AGENTS.md) §3.1).
- Кожен перехід стану — через API/контракти, з event log, версіями і idempotency; повтори callbacks не створюють дублікатів ефектів.

## Сховища і стійкість

- PostgreSQL — jobs, history, registry, tokens; Redis — черги, lease, координація rolling update.
- `recover_after_restart()` відновлює jobs після рестарту CORE; heartbeat кожні 30 с; systemd — автозапуск; startup recovery — відновлення стану.
- Активні задачі переживають `MAINTENANCE`; нові в цей час отримують `WAITING_FOR_SYSTEM`.
- `/vertep_share` (#573) — тека на системному диску, яку створює bootstrap; контейнери монтують її за тим самим абсолютним шляхом:
  - `models/` — `ollama/` (`/root/.ollama`), `comfyui/<тип>/` (`/opt/comfyui/models`, сюди ж checkpoint із Web UI), `tts/`, `stt/`, `musetalk/`; вузли беруть моделі напряму звідси;
  - `work/jobs/<job-id>/` — робочі файли job (`JOB_ROOT`); через 7 днів після погодження або скасування job вони видаляються (`WORK_RETENTION_DAYS`), запис job лишається;
  - `library/<бренд>/<персонаж>/<РР.ММ.ДД>/<id>_<назва>/` — погоджений результат (`video.mp4`, `script.md`, `publication.json`, `metadata.json` з sha256); пишеться один раз при переході job у `READY`, атомарно через `.vertep/tmp/`, з перевіркою вільного місця; автоматично не очищається;
  - `assets/{characters,brands,workflows}` — матеріали, які дає людина (`CHARACTERS_ROOT`, `BRANDS_ROOT`, `WORKFLOWS_ROOT`);
  - адміністратор по мережі може записувати й видаляти в усіх доступних йому теках, модератор лише читає; `.vertep/` — службова, по мережі прихована.
- Мережевий доступ — лише SMB (служба `samba`, `\\<сервер>\vertep_share`), вмикається в Налаштуваннях; логін і пароль ті самі, що у Web UI; адміністратор бачить усі теки, крім `system/`, і має повний запис і видалення, модератор — лише `library/` своїх брендів, тільки для читання; анонімний вхід вимкнено, доступ лише з локальних мереж (`SMB_HOSTS_ALLOW`). Облікові дані SMB (NT hash) CORE пише в `/opt/vertep/config/samba` (`0600`); секрети в `/vertep_share` не потрапляють.

## Конфігурація, а не код

- Персонажі — `characters/<id>/`; workflow — `workflows/`; ролі вузлів — `config/node_roles.json`; провайдери — `.env` + `providers.md`.
- Наявні ролі та capabilities вибираються конфігом. Нові поведінка, платформа або движок потребують відповідного адаптера/executor і погодженого scope; сам запис у конфігу не доводить готовності.

## Вибір вузла та розклад

CORE відбирає READY-екземпляри модулів і викликає `available_worker` локально.
Watchdog звіряє `scheduled_for` з UTC. Старі URL служб вибору вузла та розкладу
не впливають на виконання. Під час оновлення CLI звіряє старий план із каталогом
цільового релізу. Compose прибирає зайві контейнери, а відкат використовує
каталог попереднього релізу. Стан `license-manager` відображається в
`/api/status` у полі `license_manager`. Від нього не залежать запуск CORE і вибір вузла.

## Дані Publisher та Monitoring

Пакет `modules/publisher` розбирає DOCX і ZIP, готує мініатюри й керує
таблицею `photo_drafts`. Під час оновлення файл `.publisher-photo-posts.sqlite3`
і ключі (бренд, ID чернетки) зберігаються. CORE перевіряє доступ і веде
погодження, плани, оренду доставки й повтори в тому самому файлі.

| Дані | CORE | Monitoring |
|---|---|---|
| Готовність | Поточні перевірки, рішення про оновлення та відкат | Історія вимірювань |
| Метрики | Поточний знімок | Часові ряди й аналітика |
| Сповіщення | Активні записи та підтвердження | Історія переходів у `system_logs` |
| Журнали | Коротка діагностика | Збереження й ротація в модулі |

CORE зберігає завершене сповіщення в `alerts.json` до підтвердження запису
в PostgreSQL від Monitoring. Підтвердження містить ID та час завершення,
щоб запізніла відповідь не видалила новіший запис. Лічильник ID переживає
перезапуск. Коли Monitoring недоступний, локальний `health-history.jsonl`
залишається джерелом короткої діагностики.

Обробка фото й сховище чернеток належать пакету `modules.publisher`.
Черга CORE використовує той самий файл SQLite та ідентифікатори чернеток.
API реальних тестів реєструється за наявності пакета `modules.real_tests`
і перевіряє активацію модуля. Доступ до LAB залишається в CORE.

Під час запуску налаштований бот Telegram проходить одноразову міграцію.
Деактивація зупиняє polling і блокує webhook. Процеси зі спільним файлом
offset використовують файлове блокування. Цей механізм не координує вузли
з незалежними файловими системами.

### Межа Telegram Gateway

Модуль Telegram формує меню, розбирає команди й обирає дію для callback.
Gateway у CORE звіряє запит із початковим повідомленням, перевіряє чат,
права та доступ до завдання. Модуль не записує Job. Погодження з панелі
й бота використовують спільну операцію CORE та журнал завдання.
[Опис протоколу](../modules/telegram/README.md) пояснює, хто зберігає
токен і коли можна підтвердити отримані повідомлення.

### Профілі під час генерації

Каталоги `CHARACTERS_ROOT` і `BRANDS_ROOT` потрібні для початкового
заповнення й імпорту. Під час роботи джерелом профілів є модулі Characters
і Brands. Межу перевіряє `tests/test_profile_boundaries.py` у CORE, Worker
та адаптері навчання LoRA.

Під час приймання завдання з профілем CORE фіксує дані персонажа без
`publishing`, метадані бренду й перевірені за SHA-256 зображення.
Знімок і файли зберігаються у `CONFIG_ROOT/job-profiles` поза публічними
артефактами завдання. Резервна копія має включати цей каталог.
Після перезапуску завдання читає знімок. Для старих завдань без списку
зображень ще потрібен Characters. Якщо модуль недоступний під час
отримання зображень для нового завдання, API повертає 503.

### Підготовка єдиного сховища (#651)

Цільове дерево: `library/<brand>/<character>/references/` та
`library/<brand>/<character>/<РР.ММ.ДД>/<id>_<назва>/`,
`knowledge/<character>/`, `ai/{models,workflows}/`, `tmp_work/{jobs,tmp}/`,
`inbox/`, `system/{storage,logs,backups,sprites}/`. Для нових результатів
використовуються стабільні ідентифікатори персонажа та закріплена тека бренду.
Старі `library_path` залишаються дійсними.

Підготовчий код містить перевірюване копіювання, переміщення моделей без
дублювання на одному розділі та вузький Gateway-контракт файлових операцій.
Доступ до контракту вимагає чинного module token Characters і дозволу
`characters.files`; Characters 0.0.4.27 оголошує цей вузький дозвіл та
потребує CORE від 0.0.6.38. Нові references (зокрема зображення, вибрані як
спрайт у Virtual Studio) та файли Knowledge записуються через CORE,
з перевіркою розміру й SHA256, без fallback-запису у volume. Міграція
m005 додає явно позначені metadata для shared-файлів; немігрувані старі
references читаються лише за старим обліком і перевіряються. Повторна
записана копія допускається тільки для ідентичних байтів.
Контейнери модулів не отримують bind-mount.

`modules/characters/storage_migration.py::migrate_character` копіює та
повторно читає файли зі звіркою SHA256/розміру, після чого перемикає
metadata одного персонажа транзакційно. Старі байти зберігаються для
відкату. Цей крок ще не підключений до автоматичного Update Manager:
для остаточного переходу потрібний drain всіх writers, міграція інших
шляхів/volume, спільні Knowledge-посилання та повний rollback/READY gate.
Не випускати як завершену міграцію і не видаляти старі дані.
