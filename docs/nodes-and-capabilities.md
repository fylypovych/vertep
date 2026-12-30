# Вузли та capabilities

> Статус: чинний | Аудиторія: розробник, оператор | Канон: [AGENTS.md](../AGENTS.md) §3, §14–§15.


Універсальний Worker підтверджує готовність через автентифікований heartbeat. Вузол автоматично отримує права на задачі своїх модулів (рішення власника 19.12.2026); набір, збережений адміністратором, автоматика не змінює. Worker зберігає останню успішно застосовану конфігурацію провайдерів у `worker-provider-config.json` і підтверджені дозволи capabilities у `synced-node-config.json` (`0600`). Збій зв'язку з CORE не спричиняє перезапуск справного Worker; автономність вузла обмежена останнім підтвердженим станом.

## Універсальні вузли та компоненти

За #566/#567 старий каталог `config/node_roles.json` вилучено. Склад служб визначає підписаний `config/deployment-services.json`, а застосований план на хості — `config/deployment-plan.json` (`schema: 2`):

- `core` — системні служби CORE + API + Dispatcher + Scheduler + Redis + PostgreSQL + License Manager + Certificate Manager + proxy + web-ui + Update Agent (і локальний системний Worker).
- `worker` — системні служби універсального вузла (`worker`, `update-agent`).
- Функціональні модулі (`image`, `text`, `audio`, `publisher`, `backup`, `monitoring`) — обираються в модульному Wizard на CORE та в Web UI → **Модулі**; базові функції Backup і Monitoring працюють незалежно від активації їхніх модулів.

Адміністратор керує встановленням модулів, дозволами та node placement у **Модулі**, а дозволами capabilities кожного вузла — у **Вузли → `<вузол>`** (`PUT /api/nodes/{node_id}/capabilities`) та політиками розподілу задач (`GET/PUT /api/settings/dispatch`). У модальному вікні додавання вузла доступне лише приєднання універсального вузла (`worker`). Готовність вимірюється окремо від сумісності та placement. Відкликаний вузол (`POST /api/nodes/<id>/revoke`) одразу втрачає dispatch і всі звітовані ним екземпляри модулів; наскрізний сценарій перевіряють `tests/test_install_join_modules_e2e.py` і `tests/test_issue_567_capabilities_and_policies.py`.

## Capabilities

Приклади каталогу: `image_generation`, `image_upscale`, `controlnet`, `inpainting`, `video_generation`, `video_assembly`, `text_generation`, `speech_synthesis`, `publishing`, `backup`, `metrics`, `logs`, `alerting`. Назви task (`voice`, `publish`) та назви capabilities не тотожні; актуальні профілі виконання задає `config/deployment-services.json`. Worker передає виявлені capabilities (`detected_capabilities`) і підтверджує їх self-test; CORE автоматично дозволяє capabilities його модулів, а адміністратор може обмежити їх (`allowed_capabilities`), а диспетчер враховує лише дозволені й перевірені capabilities, VRAM, readiness моделей, свіжість self-test і політики `/api/settings/dispatch` (`require_self_test`, `allow_core_worker_execution`, `capability_nodes`, `worker_turn_timeout_seconds`).

Вузол, визначення модуля та встановлений на вузлі екземпляр модуля — окремі ідентичності; readiness екземпляра, placement адміністратора, LAB placement і schema manifest описані в [Module Contract](architecture/contracts/module_contract.md).

## Реєстрація Worker

1. Bootstrap запускає базові служби; у Wizard обирають «Приєднати Worker». Під час enrollment Worker готує CSR і ключі вузла.
2. У Wizard вводяться Core URL + Registration Token (`VT-XXXX-XXXX-XXXX`, TTL 15 хв, одноразовий; таблиця `node_registration_tokens`).
3. Worker шле `/api/nodes/register` (CSR, capabilities, hardware, `enrollment_id`).
4. Core видає JWT + Worker Secret + конфігурацію; можливий mTLS (`NODE_MTLS_REQUIRED=true`).
5. Worker проходить self-test, з'являється у Web UI.

`enrollment_id` — стабільний локальний ідентифікатор enroll-спроби, який Worker
зберігає у `pki/enrollment.id` і передає на кожній спробі. Одноразовий токен
згортається при першій успішній реєстрації: якщо відповідь Core загубилася,
повтор із тим самим `enrollment_id` для того самого `node_id` не повертає
`401`, а перевипускає свіжий secret/generation/сертифікат. Ключ зберігається
лише як HMAC, а чужий `node_id` або інший ключ не збігаються — тобто вигорілий
токен не стає способом зареєструвати будь-кого.

## Стан Worker і модулів

Базовий self-test Worker і результати активних модулів (`module_results`) відображаються окремо.

На вузлі з модулями `text` і `image` Worker тримає в пам'яті моделі лише одного рушія: перед текстом просить ComfyUI звільнити пам'ять, перед зображенням або відео вивантажує моделі Ollama. Після перемикання модель завантажується заново. Помилка звільнення записується в журнал і не зупиняє задачу.
Коли CORE більше не має для вузла роботи, Worker одразу вивантажує моделі Ollama. Стартова й періодична самоперевірка лише підтверджує, що налаштована модель Ollama встановлена, і не завантажує її; справжню відповідь моделі перевіряє самоперевірка, яку запустив адміністратор або оновлення.
CORE видає вузлу дозволи за виявленими capabilities його модулів; модуль, вимкнений
на вузлі, дозволів не дає, nonproduction (LAB) вузол автоматичних дозволів не отримує. Для кожної
capability авторитетний дозвіл CORE має збігтися з фактичною можливістю Worker
і свіжою перевіркою потрібного модуля. Після старту Worker синхронізує політику
з CORE, перш ніж брати задачі; втрата зв’язку не перериває вже прийняте виконання.

`GET /api/system/modules` показує обрані та активні модулі, фактичний стан і
докази перевірок. Розміщення модулів перевіряється окремо; Web UI показує readiness,
system components і дозволи вузла, без класифікації вузлів за ролями.

## Перехід і відкат

CORE, Worker і Web UI переходять разом (контракт Worker API 2). Плани schema 2
зберігають формат. Старі плани schema 1 не мігруються новим runtime. Чинна
реєстрація, ключі й сертифікати вузла зберігаються; старі невикористані запрошення,
що не були універсальними, перевидаються. Міграція зберігає
наявні права: явний вибір адміністратора для універсальних вузлів лишається незмінним,
а права інших вузлів далі визначаються їхніми модулями.

Це несумісна зміна структури БД. Потрібні maintenance, drain і перевірена
резервна копія застосунку, БД та конфігурації. Відкат використовує попередній
runtime і цю копію, а не запускає старий runtime на новій БД; нові зміни після
знімка не входять у відновлений стан.

## Спостереження і керування

- Heartbeat кожні 30 с; Core визначає `ONLINE / BUSY / FREE / UPDATING / OFFLINE / ERROR`.
- Remote controls: restart/update з підтвердженням виконання (ack/timeout/error), а не лише зміною бажаного стану.
- `rotate` (admin action) інварідує поточні облікові дані вузла: secret,
  JWT generation і сертифікат скидаються, старий serial потрапляє у CRL, а
  вузол відновлюється через `POST /api/nodes/{node_id}/renew` зі своїм CSR.
- Outbound-only топологія підтримується: Worker без inbound-портів працює з CORE і відновлюється після обриву мережі/reboot.
  Публікація inbound-порту для вузла без компонента CORE ламає цю модель, тому
  `core/outbound_only.py` механічно перевіряє Compose-файли репозиторію
  (`tests/test_outbound_only.py`).

## Модель ComfyUI на CORE

Для локального ComfyUI у «Налаштування → Загальне і брендинг» картка `image` приймає сумісний файл `.safetensors`. Vertep зберігає його в `models/checkpoints` під назвою, яку використовує self-test (`COMFYUI_CHECKPOINT`, типово `model.safetensors`). Неповне завантаження не публікується, а наявний checkpoint не перезаписується. Готовність зображень і відео визначає наступна самоперевірка Worker.

## Моделі Ollama

- **Встановлені моделі** — фактичний `/api/tags` локальної Ollama CORE і каталоги, які Text-вузли передають у heartbeat.
- **Каталог для завантаження** (#454) — `core/ollama_catalog.json` у складі релізу, `GET /api/system/models/catalog`. Це перелік тегів бібліотеки Ollama для генерації тексту; кожен тег і його розмір завантаження звірено з `registry.ollama.ai`. Каталог не гарантує, що ресурсів вузла вистачить. Перед релізом зі зміненим каталогом запустити `python scripts/verify-ollama-catalog.py`: відсутній тег або змінений розмір дають код 1. Недоступний чи пошкоджений файл каталогу дає 503 `model_catalog_unavailable`, а не підставлений список.
- Вибраний з каталогу або введений вручну тег передається в чинний `POST /api/system/models/pull` разом із цільовим вузлом. Пробіли на краях назви UI прибирає; назва з пробілами чи командою `ollama pull …` відхиляється до запиту. UI окремо показує неправильну назву, відсутній у бібліотеці тег, недоступну Ollama та недоступний вузол. Повторне завантаження запускає той самий pull, а невдале завантаження не додає модель до встановлених.

## Голоси TTS

- TTS runtime (`services/tts_service.py`, espeak-ng) повертає в `GET /voices` голоси як `{"id": "uk", "name": "Ukrainian"}`: `id` — мовний код espeak-ng для синтезу, `name` — його VoiceName. `GET /api/models/voices` віддає цей самий контракт `{id, name}`, а також `speed_range` і `speed_unit: words_per_minute` (#455).
- `default` — голос рушія за замовчуванням: runtime синтезує без `-v`. Це не запис каталогу, тому dispatch завдань і далі звіряє лише явно заданий голос персонажа. Цей самий `default` використовує self-test ролі Voice.
- Швидкість — параметр espeak-ng `-s`, слова за хвилину; межі задає runtime (зараз 80–450), і CORE перевіряє preview саме за ними. Синтез preview виконує Voice Worker через dispatch задачі `voice_preview`, а не CORE (i.0.0.4.70). Помилки preview мають коди (`unknown_voice`, `speed_is_outside_the_range_of_the_tts_runtime`, `tts_runtime_is_unreachable`, `voice_preview_failed`, `no_ready_voice_worker_is_available`, `voice_worker_did_not_return_audio_in_time`) без внутрішніх адрес; UI читає JSON-помилку і з відповіді-аудіо (Blob).

## Розпізнавання мовлення (STT)

- Локальний STT вимкнено за замовчуванням. Щоб вузол отримував завдання `stt`, потрібні модуль `audio` і рядок `COMPOSE_PROFILES=stt` у `/opt/vertep/.env`. Кілька профілів записуються через кому: `COMPOSE_PROFILES=lab,stt`.
- Рядок має лишатися в `.env`: за ним план розгортання додає службу `stt` і capability `speech_recognition`, а застосування модулів та оновлення його не змінюють. Разового запуску з `--profile stt` недостатньо.
- Для зовнішнього сервісу замість профілю вказується `STT_URL`; локальна служба тоді не запускається.
- Після зміни `.env` план модулів треба застосувати повторно. Якщо прибрати обидва значення, `speech_recognition` і локальна служба зникають із плану.
