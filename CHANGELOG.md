## ПРАВИЛЬНА НАЗВА: 0.0.5.39
- Після оновлення GPU-контейнери знову мали доступ до GPU лише до наступного `systemctl enable`: він сам перезавантажує systemd і знову забирав у них NVIDIA-пристрої (NVML «Generic operating system error»). `bootstrap.sh` і `vertep apply-update` тепер вмикають юніти з `--no-reload` після явного `daemon-reload`, тож перезапуск GPU-контейнерів лишається останнім; додано регресійний тест.
- Bootstrap явно створює батьківські каталоги `/vertep_share` (`work`, `assets`, `models`, `models/comfyui`) з правами `0755`, бо `install -d` під umask 077 робив їх `0700` і SMB-подання не могли їх читати; контейнер Samba виправляє такі права на наявних інсталяціях.
- Web UI: типовою панеллю стає MC, доки користувач не обере v2 або v3; сторінки персонажа й профілю відкриваються в оформленні v3 в усіх панелях, список персонажів отримав картки з аватаром і фільтр за брендом. Оновлено версію модуля Web UI до `0.0.4.50`.
- Тести реальних сценаріїв перевіряють, що S03 (ComfyUI, GPU) запускається без підтвердження деструктивних дій, а S04 (резервна копія) — лише з ним.

## ПРАВИЛЬНА НАЗВА: 0.0.5.38
- Browser E2E оновлення: тестовий CORE читає версію активного runtime через `VERTEP_ROOT`, як на інсталяції, тому перевірка запущеної версії з 0.0.5.37 більше не показує хибне FAILED після успішного оновлення.

## ПРАВИЛЬНА НАЗВА: 0.0.5.37
- Оновлення в адмінці спершу завантажує образи служб нової версії, поки система ще працює; режим обслуговування охоплює лише резервну копію та встановлення.
- Після встановлення перевіряється фактично запущена версія служб; якщо запущено не ту версію, виконується відкат, а статус не показує хибний успіх.
- Повторний запуск оновлення продовжує встановлення вже активованої перевіреної версії з наявної резервної копії; додано команди `vertep runtime-version`, `vertep prefetch-update` і `release-layout.py verify-active`.
- Додано переклади нових етапів оновлення, оновлено версію модуля Web UI до `0.0.4.49`.
- Перевірка готовності не блокує встановлення й оновлення, коли GPU лише чекає на модель зображень; адмінка й далі показує «Потрібна модель».
- Після `systemctl daemon-reload` у bootstrap і `vertep apply-update` контейнери з NVIDIA GPU перезапускаються, бо перезавантаження systemd забирало в них доступ до GPU (NVML «Generic operating system error»).
- Тести майстра першого запуску (#572, AC5) перевіряють активацію всіх чотирьох вибраних модулів застосунку з їхніми фактичними правами та відсутність повторного встановлення при повторному запуску.

## ПРАВИЛЬНА НАЗВА: 0.0.5.36
- В адмінці під загальним прогресом оновлення показано поточний етап і час останньої зміни статусу. Для завантаження та розпакування шарів образів показано назву образу, відсоток і обсяг переданих даних.
- Відновлено меню розділів налаштувань Mission Control, оновлено версію модуля Web UI до `0.0.4.48`.

## ПРАВИЛЬНА НАЗВА: 0.0.5.35
- Наповнено сторінки Mission Control для керування брендами, персонажами, задачами, воркерами та workflow ComfyUI.
- Додано огляд стану системи, журнали, опубліковані матеріали, профіль і налаштування в Mission Control.
- На сторінці розкадрування додано локалізоване повідомлення про помилку та кнопку «Скасувати».

## ПРАВИЛЬНА НАЗВА: 0.0.5.34
- Виправлено запуск CORE на Ubuntu: SMB для `/vertep_share` обслуговує Samba із підписаного Compose без дублювання порту 445 службою хоста.
- Майстер setup відкривається в Angular, який перенаправляє користувача після перевірки стану інсталяції.
- Стабілізовано тести перезапуску Redis, готовності PostgreSQL і Redis під час Docker rollback, завантаження образів та браузерних сценаріїв CORE і відкату модуля.

## ПРАВИЛЬНА НАЗВА: 0.0.5.33
- Виправлено падіння тестів 0.0.5.32: у process-тестах `claim_wait()` очікує задачу в черзі (статус задачі може з’явитися раніше самої задачі), а `result()` повідомляє про порожній claim замість `AttributeError`.
- Усунено teardown `BrokenBarrierError` у тестах життєвого циклу персонажів: фонова робота executor завершується до зупинки HTTP-сервера модуля, додано `server_close()`, fence повторно проходить barrier за довгої фонової роботи.
- `bootstrap.sh`: `docker compose pull` повторюється до трьох разів при мережевих збоях завантаження образів; для `/vertep_share` встановлюється та вмикається Samba (гостьовий SMB2-доступ, `smbd`/`nmbd`).
- Персонажі: CORE реєструє кожен маршрут один раз і передає операції з `brand_id` модулю characters через Gateway. Наявні виклики без `brand_id` зберігають сумісність. Додано маршрути активації, деактивації, can-generate і knowledge.
- Модуль персонажів: пул з’єднань PostgreSQL звільняє lock на час SQL і використовує експоненційний backoff при перепідключенні. Тести використовують окремі пули.
- Відновлення: новий `core/restore.py` — оновлення health після restore (без GPU-перевірок на CPU-хостах), створення ролей БД модулів перед restore та повний restore; `ResumeManager` делегує туди.
- Доступ і безпека: підтвердження сповіщення бере актора лише з перевіреної ідентичності запиту (без неї — 401); після завершення налаштування `/setup` редіректить на головну; після налаштування дані адміністратора без хешу пароля доступні лише автентифікованому адміністратору; `INTERNAL_API_KEY` записується в `.env` при завершенні setup.
- Операційне: `JobStore` перевіряє записуваність `JOB_ROOT` на старті; pull моделей перевіряє місце в доступному каталозі Ollama; план видалення позначає контейнери `vertep-mod-*` як модульні.
- CI запускає GPU-, database- та infrastructure-групи робіт лише за відповідних змін (`core`/`gpu`/`database`/`infrastructure` outputs; fleet-acceptance лишається безумовним за гейтом #439), а класифікація impact у `scripts/component-release.py` визначає ці групи.
- Dockerfile: генерація `VERSION`/`RELEASE_IDENTITY.json` перенесена в кінець backend-шару; `install-comfyui.sh` встановлює системні залежності ComfyUI (`libxcb*`, `libgl1`).
- Mission Control: селектор теми замінено з нативного `select` на dropdown із групами Dark/Light, swatch і позначкою активної теми; вхід після авторизації веде в обрану панель (v2/v3/mc); оновлено Playwright-сценарій #578 під новий селектор.
- Додано машинні коди та переклади для нових повідомлень помилок (`Authentication required`, `Module unavailable`, `name is required`, `image file required`) і переклади підписів селектора теми.

## ПРАВИЛЬНА НАЗВА: 0.0.5.32
- Для NVIDIA GPU-P за наявності пристрою CDI у Docker використано CDI для Worker і GPU-сервісів. Worker зберігає heartbeat і узгодження модулів під час втрати NVML та призупиняє отримання задач до повернення GPU.
- CORE повторно синхронізує TLS-пін локального Worker, а Worker перечитує пін у запущеному процесі. Старий enrollment не перезаписує оновлений сертифікат. Додано регресійну перевірку HTTPS heartbeat після ротації.
- Узгоджено SHA256 UI Publisher і підвищено версію модуля до 0.0.3.98, додано переклад «Меню» та відновлено нотатки 0.0.5.29 і 0.0.5.30.
- Узгоджено тестову перевірку готовності CORE зі штатним оновленням. Browser E2E для Mission Control перевіряє фактичну сторінку модуля «Сторіборд» в iframe. Сценарій rollback очікує завершення конкретного плану оновлення.

## ПРАВИЛЬНА НАЗВА: 0.0.5.31
- Оновлено мобільний і десктопний каркас /mc за зразком Mission Control. Додано компактну бічну навігацію, нижню мобільну панель, підрозділи налаштувань та спільні діалоги підтвердження, сповіщення і вихід із сесії.
- Перекомпоновано дашборд, логін, журнал і сторінки ресурсів. На вузьких екранах завдання й вузли відображаються картками з видимими діями. Узгоджено контраст статусів, оформлення форм і теми майстра налаштування.
- Розширено Browser E2E для #578 перевірками адаптивної навігації, підрозділів налаштувань, підтверджень, виходу із сесії та мобільних дій.
- Для #598 синхронізовано закріплений TLS-сертифікат локального Worker після оновлення сертифіката CORE.
- Для Ollama повертається HTTP 404 при видаленні відсутньої моделі. Перевірка диска перед локальним завантаженням враховує розмір моделі в каталозі. Додано тести для цих виправлень.
- До образів ComfyUI для AMD і NVIDIA додано системні бібліотеки libgl1 та libglib2.0-0.

## ПРАВИЛЬНА НАЗВА: 0.0.5.30
- Додано `fix_lab_state_permissions()` у `bootstrap-lab.sh` для прав тома `vertep-lab-web_lab-web-state`.
- Додано створення symlink `/usr/local/bin/nvidia-smi` у `bootstrap.sh` для WSL/Hyper-V GPU-P (`/dev/dxg`).
- Оновлено MC-темізацію та маршрути у `web-v2` і модулях (`#578`).

## ПРАВИЛЬНА НАЗВА: 0.0.5.29
- Виправлено `core/removal.py` для модульних контейнерів і volumes, `--resume` зі старими `PARTIAL`-журналами та shebang/підказки збереженого executor'а (`tests/test_removal.py`).
- Прибрано `RestrictSUIDSGID=true` з `installer/vertep-update.service`, оновлено `core_update_ready()` у `scripts/vertep` (ігнорування `gpu`/`cuda`/`gpu_worker` при `503` під час оновлення), додано `chmod 644` для `vertep-core.pem` у `bootstrap-lab.sh`.
- Оновлено кнопку перевірки підключення LAB (`web-v2/src/app/lab/lab-connection.component.ts`), додано `.mc-shell` темізацію та підключено всі `/mc/*` маршрути в `web-v2`.

## ПРАВИЛЬНА НАЗВА: 0.0.5.28
- Компонентний реліз публікує лише модулі зі зміненими власними файлами: зміна спільного контракту чи лише тестів запускає перевірки сумісності, але не випуск пакетів (`release_components` у `core/components.py`, `scripts/component-release.py`, `.github/workflows/component-release.yml`).

## ПРАВИЛЬНА НАЗВА: 0.0.5.27
- Узгоджено визначення впливу змін для CI й компонентних релізів, із вибірковим запуском media, bootstrap і MoneyPrinter та обов’язковими fleet-перевірками (#593).
- Додано кеш BuildKit у GHCR для runtime та компонентних образів (#594).
- Виправлено Browser E2E майстра першого запуску під чинний контракт API вибору, перевірки готовності й активації модулів (#572).

## ПРАВИЛЬНА НАЗВА: 0.0.5.26
- Додано mock `**/api/setup/complete` та перевірку кнопки `Повторна перевірка` у `test_setup_wizard_application_modules_ready_and_relaunch_no_reinstall` (`tests/test_browser_e2e.py`).

## ПРАВИЛЬНА НАЗВА: 0.0.5.25
- Додано заповнення пароля адміністратора у `test_setup_wizard_application_modules_ready_and_relaunch_no_reinstall` (`tests/test_browser_e2e.py`).
- Оновлено версію компонента `web-ui` у `modules/web-ui/manifest.yaml` до `0.0.4.47`.

## ПРАВИЛЬНА НАЗВА: 0.0.5.24
- Додано англійський переклад `"Перейти на MC": "Switch to MC"` у `web-v2/src/app/core/i18n/en.ts`.

## ПРАВИЛЬНА НАЗВА: 0.0.5.23
- Замінено `store = None` на `_LazyStore()` у `core/role_runtime.py` для коректної роботи тестів та лінивого імпорту `core.state.store`.
- Додано імпорт `find_scenario` у `core/api/real_tests.py`.
- Обмежено `SystemExit(1)` при втраті NVML у `worker/service.py` режимом `__name__ == "__main__"`.
- Додано перемикач між `v2`, `v3` та `mc` у `UiVersionService`, `header.component`, `v3-navbar.component` та `mc-nav-rail.component`.

## ПРАВИЛЬНА НАЗВА: 0.0.5.22
- Виправлено імпорт `AuthApiService` у `web-v2/src/app/mc/mc-nav-rail.component.ts` для збірки Angular (`Browser E2E`, `test_web_ui_container.py`).
- Додано `store = None` у `core/role_runtime.py` для сумісності з тестами при збереженні лінивого імпорту `core.state.store`.
- Додано автоматичний вихід `worker/service.py` при втраті NVML/GPU після попередньої успішної ініціалізації для авторестарту контейнера.

## ПРАВИЛЬНА НАЗВА: 0.0.5.21
- Виправлено `bootstrap.sh` для завантаження `scripts/vertep-cli.py` із перевіркою SHA256.
- Узгоджено Browser E2E тест `test_setup_wizard_application_modules_ready_and_relaunch_no_reinstall` (#572 AC5).
- Виправлено імпорт `Path` у `core/pull_executor.py` та монтування `/root/.ollama/models` у `deploy/docker-compose.yml` (#573).
- Виправлено імпорт `core.module.gateway` у `core/api/resources.py` (#589, #592).
- Оптимізовано порядок шарів у `Dockerfile` (`VERSION`/`RELEASE_IDENTITY.json` після `pip install`) (#594).
- Застосовано `adminOnly` у `McNavRailComponent` та параметр маршруту `modules/:moduleId` у `app.routes.ts` (#578).
- Додано `fetch-depth: 0` та `BASE_SHA` для PR у `.github/workflows/ci.yml` (#593).
- Додано `libxcb1` у ComfyUI Dockerfiles, узгоджено `requires_confirmation` у `core/api/real_tests.py` та додано retry у `installer/vertep-update-check.service` (#595).

## ПРАВИЛЬНА НАЗВА: 0.0.5.20
- Узгоджено правила `AGENTS.md` та `docs/agent-rules/issues.md`: закріплено обов'язок завжди публікувати підсумковий коментар у Issue після будь-яких внесених змін або стендових перевірок.

## ПРАВИЛЬНА НАЗВА: 0.0.5.19
- Скорочено AGENTS.md. Процедури роботи з Issues, релізів, лабораторії та делегування винесено в окремі регламенти. Перед змінами й стендовими перевірками потрібно прочитати всі коментарі до Issue.
- Створення персонажа через CORE також намагається зареєструвати його в модулі Characters. Якщо модуль не знаходить персонажа, CORE перевіряє локальний конфіг.
- Модуль Characters відновлює з’єднання з БД і повторює запит після помилки зв’язку.
- Перед локальним завантаженням моделі Ollama перевіряється вільне місце. Імпорти перевірок готовності ролей перенесено в захищені блоки.

## ПРАВИЛЬНА НАЗВА: 0.0.5.18
- Виправлено дублікати ключів `needs:` / `if:` у `moneyprinter-pinned-*` та прибрано `if:` із `fleet-*` jobs у `.github/workflows/ci.yml` (#593).

## ПРАВИЛЬНА НАЗВА: 0.0.5.17
- Додано вибірковий запуск важких jobs (`moneyprinter`, `bootstrap`, `media`, `fleet`) у `.github/workflows/ci.yml` за фактичним впливом змін (#593).
- Спрощено перевірку `/modules` у `test_setup_wizard_application_modules_ready_and_relaunch_no_reinstall` (`tests/test_browser_e2e.py`).

## ПРАВИЛЬНА НАЗВА: 0.0.5.16
- Виправлено порядок `_mock_session(page)` і перехоплення `/api/modules*` у `test_setup_wizard_application_modules_ready_and_relaunch_no_reinstall` (`tests/test_browser_e2e.py`).

## ПРАВИЛЬНА НАЗВА: 0.0.5.15
- Виправлено мок `GET /api/modules` (`module_id`, `label`, `state: "ACTIVE"`) у `test_setup_wizard_application_modules_ready_and_relaunch_no_reinstall` (`tests/test_browser_e2e.py`).

## ПРАВИЛЬНА НАЗВА: 0.0.5.14
- Оновлено версію компонента `web-ui` у `modules/web-ui/manifest.yaml` до `0.0.4.46`.

## ПРАВИЛЬНА НАЗВА: 0.0.5.13
- Пропущено (`test.skip`) застарілий браузерний сценарій `prepare-core-*` у `web-v2/tests/health-roles-449-450.spec.ts` після переходу на нову модель модулів (#566/#567).

## ПРАВИЛЬНА НАЗВА: 0.0.5.12
- Оновлено очікувані права `state.json` на `0o644` у `tests/test_application_modules_host.py`.
- Додано англійський переклад для `Шаблони` (`Workflows`) у `web-v2/src/app/core/i18n/en.ts`.
- Збільшено таймаут очікування `prepare-core-*` після `reload()` у `web-v2/tests/health-roles-449-450.spec.ts`.

## ПРАВИЛЬНА НАЗВА: 0.0.5.11
- Worker читає файл стану модулів, який записує виконавець хоста. Права читання встановлюються до атомарної заміни файла.
- Панель `/mc` отримала маршрути до сторінок Vertep, бічну навігацію, мобільне меню й вибір теми.
- Додано браузерне покриття маршрутів і мобільного меню `/mc`. Уточнено очікування стану розгортання після перезавантаження сторінки перевірок.

## ПРАВИЛЬНА НАЗВА: 0.0.5.10
- Додано Browser E2E тест `test_setup_wizard_application_modules_ready_and_relaunch_no_reinstall` у `tests/test_browser_e2e.py` (перевірка готовності модулів застосунку до `READY` та відсутності повторного встановлення при повторному запуску майстра, #572).
- Прибрано перехідний fallback `os.getenv("NODE_ROLE")` у `core/first_run.py`, `core/api/system.py` та `core/api/setup.py` (#576).

## ПРАВИЛЬНА НАЗВА: 0.0.5.9
- Оновлено логіку видалення (`core/removal.py`), налаштування (`core/api/setup.py`, `core/api/system.py`, `core/api_error_codes.json`), веб-інтерфейс (`web-v2`) та `bootstrap.sh`.
- Покращено Lab (`lab/api.py`, `lab/cli.py`, `lab/issue_dispatch.py`, `deploy/lab/web`) та модуль `characters`.
- Оновлено документацію (`docs/installation.md`, `docs/lab.md`) та тести (`tests/`).

## ПРАВИЛЬНА НАЗВА: 0.0.5.8
- Майстер першого запуску показує прогрес завантаження відсутньої моделі Ollama та дозволяє скасувати або повторити завантаження. API прогресу доступний для завантажень, запущених у майстрі.

## ПРАВИЛЬНА НАЗВА: 0.0.5.7
- CORE щогодини оновлює список відкликаних сертифікатів вузлів. Проксі читає CRL з окремого каталогу й перезавантажує конфігурацію після атомарної заміни файла.
- CORE приймає підтвердження готовності до оновлення від незайнятого Worker після відновлення зв’язку зі стану `OFFLINE` або `ERROR`.
- Список вузлів повертає ідентифікатор для відкриття деталей навіть у записах, де було збережено лише ім’я вузла.
- Панель оновлень показує, чи триває завершення завдань, чи очікується підтвердження готовності від вузлів.
- Журнал Worker показує шлях невдалого запиту до CORE та HTTP-статус або тип мережевої помилки.

## ПРАВИЛЬНА НАЗВА: 0.0.5.6
- Dispatcher продовжує працювати на файловій системі лише для читання та записує помилки вибору Worker.
- Під час створення Job CORE може завантажити профіль із модуля Characters, якщо локальний профіль недоступний.
- Monitoring записує автентифікованого користувача під час підтвердження сповіщення.
- Brands повторно підключається до PostgreSQL, якщо попереднє з’єднання стало недоступним.
- SMB створює каталог бібліотеки й налаштовує доступ до кореня спільної теки та бібліотеки.
- Майстер передає вибір моделі Ollama штатному розгортанню без окремого кроку завантаження та дозволяє відкрити панель під час встановлення модулів.

## ПРАВИЛЬНА НАЗВА: 0.0.5.5
- Поетапне оновлення використовує основну мережу Compose для підключення до PostgreSQL із хоста. Явно налаштований `DATABASE_URL` зберігає пріоритет.
- Bootstrap перевіряє вільне місце на файловій системі каталогу інсталяції й показує, скільки місця бракує.

## ПРАВИЛЬНА НАЗВА: 0.0.5.4
- Ізольовано стан налаштувань у конкурентному тесті Lab, щоб підставна адреса ресурсу не потрапляла до наступних тестів.
- Тест оренди GPU показує причину блокування та перевіряє, що зайнята черга відхиляє запит.
- Прискорено відкриття журналу відкату модуля. API фільтрує записи перед маскуванням вмісту записів, які повертає клієнту.
- Стабілізовано браузерну перевірку збереження стану сповіщення Monitoring після перезапуску CORE. Сценарій відокремлює час перезапуску від прискореної перевірки втрати heartbeat.

## ПРАВИЛЬНА НАЗВА: 0.0.5.3
- Виправлено майстер першого запуску (`web-v2/src/app/setup/setup.component.ts`): повернуто збереження даних про обладнання, тож крок «Обладнання» показує архітектуру, а без GPU модуль зображень знову вимикається; вибір моделі Ollama (`effectiveBackendModel`, `needsDownload`) більше не кешує першу модель і бачить зміну вибору.
- Browser E2E майстра (`web-v2/tests/setup-wizard.spec.ts`) отримує список встановлених моделей Ollama, тож крок завантаження моделі пропускається, коли модель уже є.
- Проба відкату bootstrap у CI (`scripts/qualify_ubuntu_bootstrap.py`) повертає прихований `node-ca.key` одразу після зафіксованого збою, до автоматичного `vertep rollback`, щоб відкат міг запустити CORE; оновлено `tests/test_qualify_ubuntu_bootstrap.py`.
- Піднято версії компонентів зі змінами в 0.0.5.1: `web-ui` 0.0.4.41, `lab` 0.0.4.43 (випуск компонентів відмовляв через зайняті теги).

## ПРАВИЛЬНА НАЗВА: 0.0.5.2
- Виправлено бібліотеку `/vertep_share/library` (#573): `library_path` job використовується лише якщо тека справді лежить усередині `library/` (`core/library.py::exported_folder`), тож `publication.json` не пишеться поза бібліотекою.
- Очищення робочих файлів погодженого job (`core/maintenance.py::cleanup_work_files`) пропускає job без перевіреної копії `video.mp4` у бібліотеці, щоб не втратити відео.
- Імпорт проєкту (`core/api/jobs.py::import_project`) скидає `library_path` і `work_cleaned_at` джерела; додано тест `tests/test_library_share.py::test_library_path_outside_library_is_never_used`.

## ПРАВИЛЬНА НАЗВА: 0.0.5.1
- Дороблено спільне сховище `/vertep_share` за рішеннями власника (#573): корені job, персонажів, брендів і workflow перенесено в `/vertep_share/work/jobs` і `/vertep_share/assets/*`, моделі ComfyUI/Ollama/TTS/STT/MuseTalk — у `/vertep_share/models`, вузли беруть моделі напряму зі спільної теки (`deploy/docker-compose.yml`, `scripts/apply-deployment.py`); bootstrap створює структуру теки, systemd-служби отримали доступ до `/vertep_share`.
- Додано бібліотеку готових відео (`core/library.py`): після переходу job у READY відео, сценарій, дані публікації та `metadata.json` (sha256) атомарно копіюються в `library/<бренд>/<персонаж>/<РРРР>/<ММ>/<дата>_<назва>_<id>`, з перевіркою вільного місця; тека бренду закріплюється за `brand_id` без перезапису чужих; поля `library_path` і `work_cleaned_at` у job.
- Робочі файли job (`work/`) очищаються через 7 днів після погодження чи скасування (`core/maintenance.py::cleanup_work_files`, щогодини в `core/runtime.py`).
- Додано службу SMB `samba` (`docker/samba/`): шара `vertep_share` з логіном і паролем Web UI (NT-hash без зберігання пароля у відкритому вигляді, файли 0600), адміністратори бачать усю теку й пишуть лише в `inbox/`, модератори — лише `library/` і `assets/brands/` своїх брендів, тільки читання; перемикач і довідка в налаштуваннях Web UI (`share.section.ts`), синхронізація облікових записів під час входу, зміни пароля, ролі та видалення користувача.
- Резервні копії включають `/vertep_share/library` і `/vertep_share/assets` (backup-service і `vertep` CLI), без `work/` і `models/`; порожня бібліотека зберігається в архіві.
- Образ `samba` додано до релізу (`release.yml`, `deployment-services.json`, `update-runtime-env.py`, `qualify-release.py`).
- Виправлено: повернуто маршрут `GET /api/setup/health`; збережений вибір модулів CORE (включно з порожнім) більше не перекривається типовим; у `lab/api.py` додано пропущений імпорт `Any`; `lab/issue_dispatch.py` приймає контракти задач.
- Прибрано окремий шаблонний Playwright workflow (`playwright-e2e.yml`, `playwright.config.py`, `tests/e2e/test_example.py`); README посилається на `browser-e2e.yml` і `docs/testing.md`.
- Оновлено документацію (`docs/architecture.md`, `docs/installation.md`, `docs/backup-restore.md`, `AGENTS.md` §14), переклади й код помилки `shared_models_insufficient_space`; додано тести `tests/test_library_share.py`, `tests/test_share_settings.py`, оновлено пов'язані тести.

## ПРАВИЛЬНА НАЗВА: 0.0.5.0
- Додано вибір модель Ollama та крок завантаження моделі у майстрі першого запуску (#573 Part A): розділи «Встановлені» / «Доступні для завантаження» / «Інша модель…», введення власної назви моделі, розмір у ГБ, старт/скасування/опрошення прогресу через `/api/setup/models/pull`, перевірка вільного місця у `/vertep_share/models/ollama`.
- Додано спільне сховище `/vertep_share` з SMB-доступом (#573 Part B): `core/shared_storage.py` (шляхи моделей Ollama/ComfyUI/TTS/STT/MuseTalk, бібліотека, робочі завдання, асети, інбокс, `.vertep/tmp`, `ensure_layout`, `atomic_write`, `sha256_file`, `free_space_bytes`, `has_space`), `core/share_settings.py` (налаштування SMB як інтеграційний секрет `vertep_share_smb`), `GET/PUT /api/settings/share`, захоплення налаштувань спільного сховища у знімку резервного копіювання (`core/backup/workflow.py`), волуми Ollama і ComfyUI підключені до `/vertep_share` у `deploy/docker-compose.yml`.
- Додано документування запуску браузерних E2E тестів (Playwright) у README.md і `requirements-browser.txt` (`pytest-playwright`), тести готовності середовища у `tests/test_environment_readiness.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.99
- Виправлено безпеку модуля Characters за security review (#575): небезпечний `source_id` джерела знань відхиляється (path traversal, `modules/characters/knowledge_logic.py`); `actor` для incidents задає лише CORE, модератор відкриває incidents тільки на персонажів свого бренду (`modules/characters/characters_module.py`); DOCTYPE/ENTITY у DOCX блокується на рівні парсера, зокрема в UTF-16 (`worker/knowledge_extractor.py`).
- Додано стани знання персонажа (#575 D1): поле `epistemic_state` (`knows`/`suspects`/`believes_false`/`unaware`/`conceals`) у знаннях Characters, міграція `m003_epistemic_state`, модуль `characters` 0.0.4.22; `unaware` не потрапляє в контекст, `conceals` не передається іншим персонажам через спільний доступ, позначки станів у контексті для LLM (`core/knowledge_context.py`).
- Додано шаблон ComfyUI `workflows/video/ltx23-t2v.json` для LTX-2.3 на вбудованих LTXV-вузлах (#575 D4): метадані з мінімумом 32 GB VRAM і умовами LTX-2 Community License, плейсхолдери `LTX_MODEL`/`LTX_TEXT_ENCODER`/`LTX_DISTILLED_LORA` (`adapters/comfyui.py`), перелік `ltx23_nodes` в образах `docker/comfyui-nvidia` і `docker/comfyui-amd`.
- Додано тести: `tests/test_character_knowledge_506.py` (безпека, стани знання, спільний доступ), `tests/test_ltx23_workflow_575.py`, оновлено `tests/test_characters_lifecycle_e2e.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.98
- Виправлено i18n-контракт Web UI та API: додано англійський переклад `Сторіборд` (`web-v2/src/app/core/i18n/en.ts`) і коди та тексти помилок (`core/api_error_codes.json`, `web-v2/src/app/core/i18n/api-errors.ts`) для 7 повідомлень завантаження ComfyUI checkpoint.
- Оновлено тести майстра першого запуску під зміни `0.0.4.96`: актуальні заголовки секцій у `tests/test_bootstrap_wizard.py` та очікування/застосування `PENDING` `deployment-request.json` перед завершенням налаштування у `tests/test_setup_control_readiness.py`, `tests/test_node_process_acceptance.py` і `tests/test_install_join_modules_e2e.py`.
- Виправлено перевірку відкату `ubuntu-bootstrap-lifecycle` (`scripts/qualify_ubuntu_bootstrap.py`, `tests/test_qualify_ubuntu_bootstrap.py`): ін'єкція збою після активації тимчасово прибирає `tls/node-ca.key` замість пошкодження `config/deployment-plan.json`, щоб `vertep rollback` проходив `/api/health/ready` без HTTP 500, і перевіряє відповідну діагностику.

## ПРАВИЛЬНА НАЗВА: 0.0.4.97
- Додано завантаження локального checkpoint ComfyUI (`.safetensors`) частинами з валідацією заголовка через API `GET`/`POST /api/system/models/comfyui-checkpoint` (`core/comfyui_checkpoint.py`, `core/api/system.py`), монтування `./models/checkpoints` у `deploy/docker-compose.yml` та компонент `ComfyuiCheckpointComponent` у Web UI з переходом зі сторінки стану системи.
- Уточнено перевірку `check_gpu_worker` (`core/health_checks.py`): стан `health_gpu_model_missing` враховується лише для активного вузла зі свіжим heartbeat.
- Додано маршрутизацію хостового DSN `UPDATE_DATABASE_URL` на IP PostgreSQL в основній мережі Compose (`core/update_lease.py::update_database_url`, `core/operations.py`, `core/system_state.py`, `scripts/startup-recovery.py`), щоб хостові служби оновлення й відновлення не блокувалися правилами `pg_hba` модульних мереж.
- Додано режим `--connect-only` у `bootstrap-lab.sh` та компонент `LabConnectionComponent` для підключення вже встановленої LAB із модального вікна «Додати вузол» і «Налаштування → Система».
- Виправлено видачу підписаного UI `ui/index.html` у модулі `monitoring` (`modules/monitoring/monitoring_module.py`, версія `0.0.4.18` у `modules/monitoring/manifest.yaml`).
- Оновлено Web UI (`web-v2/`): вибір головного референс-зображення персонажа (`primary_reference`) у профілі, картках і брендах; окрема форма редагування ролі й брендів користувача; відображення типу вузла без керування deployment-ролями у деталях вузла; оновлено переклади, документацію (`docs/lab.md`, `docs/nodes-and-capabilities.md`) та тести.

## ПРАВИЛЬНА НАЗВА: 0.0.4.96
- У майстрі першого запуску додано вибір модулів «Бренди», «Персонажі» та «Сторіборд» із показом прав.
- Відокремлено перевірки вузла від встановлення модулів. Підсумок майстра показує фактичний стан кожного вибраного модуля та помилки.
- Вибрані модулі реєструються в каталозі після підтвердження налаштувань. Розміщення й активація чекають підтвердженого розгортання та готовності локального Worker.
- Оновлено документацію щодо вбудованих модулів виконання й перевірки API та браузерного майстра.

## ПРАВИЛЬНА НАЗВА: 0.0.4.95
- Оновлено `scripts/qualify_ubuntu_bootstrap.py`: перевірка відкату bootstrap бере лише релізи від `0.0.4.88`, бо bootstrap `0.0.4.85` зупиняється на помилці `jq` до відкату; якщо інших сумісних релізів немає, сценарій пропускається до наступного релізу.
- Додано тест вибору релізу для перевірки відкату в `tests/test_qualify_ubuntu_bootstrap.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.94
- Оновлено `tests/test_no_secrets_acceptance.py`: виклик `/api/logs` передає запит адміністратора, бо з `0.0.4.92` endpoint визначає користувача з `request.state`.
- Оновлено `tests/test_publisher_delegation.py`: тестова відповідь `/health` містить HTTP-статус, який тепер перевіряє `worker/application_supervisor.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.93
- Web UI v3 став панеллю за замовчуванням: v2-маршрути відкриваються у відповідному розділі v3, v2 — лише за явним вибором перемикачем (`core/ui-version.guard.ts`, `ui-version.service.ts`).
- Прискорено `GET /api/status`: замість мережевих перевірок провайдерів використано `nonblocking_provider_matrix()`; на стенді запит тривав 44–57 с, через що v3 не показувала ресурси, а стан системи лишався «Невизначений».
- У «Ресурсах системи» (v2 і v3) додано GPU за даними вузлів: навантаження, VRAM і кількість GPU; з головної сторінки v2 прибрано таблицю воркерів, що дублювала розділ «Вузли».
- Модуль `characters` (`0.0.4.21`) приймає референс персонажа як файл зображення, а не лише JSON з `data_base64`; завантаження фото з панелі більше не дає «API модуля не відповідає».
- Персонажі: власник-бренд обирається зі списку брендів (v2 і v3), у v3 шаблон генерації обирається зі списку шаблонів, дубль поля Workflow прибрано, референси можна додати до першого збереження, кнопки «Скасувати»/«Зберегти» перенесено вгору до «Видалити», додано відступи між блоками.
- Бренди v3: додано призначення модератора бренду та кнопку «Новий персонаж» із вибраним брендом.
- Повідомлення стану оновлення перекладено українською; додано відсутні англійські переклади Web UI.
- Оновлено тести: Browser E2E закріплено на v2, застарілі перевірки меню й форми бренду, тест завантаження файлу референса в модулі `characters`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.92
- Завершено керування вбудованими застосунками та їхнім видаленням із Web UI: оновлено каталог модулів, стан установлення, видалення даних і застосування змін у Compose.
- Поновлено інтерфейс майстра першого запуску, брендів, ролей Worker, журналів і сповіщень, а також додано редактор бренду та нові моделі API.
- Виправлено ініціалізацію та повторну перевірку офіційних модулів під час першого запуску, включно з lifecycle і локальним Worker.
- Посилено перевірки environment readiness, видалення модулів, Browser E2E та маршрутів Web UI.

## ПРАВИЛЬНА НАЗВА: 0.0.4.91
- Виправлено пошук чернетки компонентного релізу за адресою, яку повернув GitHub, із повторними спробами перед перевіркою артефактів.
- Оновлено Browser E2E для перевірки базової адреси CORE в майстрі реєстрації вузла.
- Стабілізовано перевірку відновлення задачі storyboard в Redis після перезапуску CORE.

## ПРАВИЛЬНА НАЗВА: 0.0.4.90
- Оновлено браузерні тести налаштувань публікації та ключів інтеграцій (`web-v2/tests/issue-453.spec.ts`, `web-v2/tests/settings-panels.spec.ts`) відповідно до актуального інтерфейсу.
- Підвищено версію модуля `lab` до `0.0.4.42` (`deploy/lab/manifest.yaml`) та модуля `publisher` до `0.0.3.97` (`modules/publisher/manifest.yaml`, `modules/publisher/app/manifest.yaml`) для усунення колізій тегів у `Component releases`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.89
- Завершено вилучення deployment-ролей за #567: видалено legacy-каталог `config/node_roles.json` і прибрано залежність від нього в `core/`, `scripts/`, `deploy/docker-compose.yml`, `config/components.json`, документації (`AGENTS.md`, `docs/`) та тестах.
- Додано керування capabilities універсального вузла під контролем CORE (`PUT /api/nodes/{node_id}/capabilities` з RBAC і аудитом, `core/node_registry.py`, `core/api/nodes.py`, `core/api/workers.py`) та інтерфейс керування capabilities у Web UI (`web-v2/src/app/worker-detail/`).
- Додано адміністративні політики розподілу задач (`GET`/`PUT /api/settings/dispatch`, `core/turns.py`, `core/dispatcher.py`) із параметрами `require_self_test`, `allow_core_worker_execution` та `capability_nodes`.
- Реалізовано локальну синхронізовану копію дозволених capabilities на Worker (`synced-node-config.json`, `worker/node_role.py`, `worker/service.py`) із виявленням апаратних capabilities (`detect_hardware_capabilities`) і перетином із дозволеними.
- Додано набір тестів `tests/test_issue_567_capabilities_and_policies.py` та оновлено наявні модульні, інтеграційні й E2E-тести.

## ПРАВИЛЬНА НАЗВА: 0.0.4.88
- Додано підтримку підписаної секції `deployment.execution` у release contract, `config/deployment-services.json` та `bootstrap.sh` без залежності від `node_roles.json` (#567).
- Інтегровано універсальне приєднання вузла (`worker`) через First Run Wizard (`core/api/setup.py`, `web-v2/`) із перевіркою HTTPS-адреси, сертифіката CORE, токена та збереженням mTLS-сертифіката вузла.
- Додано підтримку локального системного воркера CORE (`system_only`) без capabilities та визначення типу вузла з модульного плану (`deployed_node_kind`, `execution_profiles`) у `core/`, `worker/` і `scripts/`.
- Оновлено CLI `vertep`, `watchdog.py`, `apply-deployment.py`, документацію (`AGENTS.md`, `docs/`) та відповідні модульні й E2E-тести.

## ПРАВИЛЬНА НАЗВА: 0.0.4.87
- Почато retirement deployment-ролей за #567. Прибрано параметри автоматичного вибору ролей із bootstrap і preflight.
- Додано підписаний перелік сервісів для CORE, Worker і модулів. Новий план розгортання зберігає системні компоненти й вибрані модулі.
- Worker читає застосований план, а Wizard на CORE передає ідентифікатори модулів із підписаного переліку.
- Додано одноразовий токен для реєстрації вузла без deployment-ролі та план лише із системними службами Worker.
- Оновлено документацію та автоматизовані перевірки. Інтеграція універсального приєднання з Wizard і повне вилучення старого каталогу залишаються в #567.

## ПРАВИЛЬНА НАЗВА: 0.0.4.86
- LAB: додано живий список GitHub Issues, передавання вибраного Issue на виконання та інтерфейс реальних тестів. Роботу з GitHub Issues перенесено з CORE до LAB (#561).
- Майстер першого запуску: додано вибір модулів «Бренди», «Персонажі», «Сторіборд» і «Моніторинг» (#562).
- Прибрано спільні облікові дані публікації з Web UI v2 і v3. Канали та їхні облікові дані налаштовуються в картці бренду.
- Оновлено перевірки інфраструктури, конфігурацію proxy, CI і тести.

## ПРАВИЛЬНА НАЗВА: 0.0.4.85
- CI `ubuntu-bootstrap-lifecycle`: на образ core, зібраний із commit, перемикаються лише ті сервіси, які bootstrap уже запустив на образі core (`docker compose up -d --no-deps`). Раніше `up -d` піднімав усі сервіси compose (GPU, worker тощо), і job падав, бо вони не ставали здоровими (`scripts/qualify_ubuntu_bootstrap.py`).

## ПРАВИЛЬНА НАЗВА: 0.0.4.84
- CI `ubuntu-bootstrap-lifecycle` перевіряє поновлення TLS-сертифіката на коді поточного commit (рішення власника 30.11.2026): після встановлення останнього опублікованого релізу сервіси на образі core (core, certificate-manager та інші) перемикаються на образ core, зібраний із цього commit (`scripts/qualify_ubuntu_bootstrap.py`). Раніше job перевіряв лише опублікований реліз і блокував release gate помилкою, вже виправленою в коді; тести `tests/test_qualify_ubuntu_bootstrap.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.83
- Поновлений TLS-сертифікат знову підхоплюється proxy без перезапуску (регресія з 0.0.4.71): proxy монтує `vertep.crt`/`vertep.key` окремими файлами, щоб не бачити `node-ca.key`, а certificate-manager замінював їх новими (`os.replace`), тож змонтований файл лишався старим. Тепер наявні файли перезаписуються на місці (`services/certificate_service.py`); тест `tests/test_role_services.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.82
- CORE не запускався після перезапуску сервісів (`pg_hba.conf rejects connection ... no encryption`): PostgreSQL приєднувався до мереж модулів під alias `postgres`, і CORE, що теж у цих мережах, резолвив свій DSN в адресу мережі модуля, де `pg_hba` пускає лише роль модуля. Тепер PostgreSQL у мережах модулів має alias `module-postgres` (`scripts/apply-deployment.py`), модулі отримують цю адресу через `VERTEP_MODULE_DATABASE_HOST` (`deploy/docker-compose.yml`); PostgreSQL, приєднаний старим релізом під `postgres`, перепідключається. База одна — `vertep`, модулі у своїх схемах.
- Вбудований модуль, встановлений за попереднього релізу, активується: перед активацією запис lifecycle оновлюється до маніфесту й міграцій поточного релізу (`core/module/lifecycle.py`), бо Worker запускає контейнер цього релізу і self-test порівнює саме його версію. Раніше monitoring, storyboard і characters лишалися INSTALLED без схем у БД.
- Characters 0.0.4.20: `/health` перевіряє лише роботу контейнера, як brands, storyboard і monitoring; раніше готовність чекала облікових даних БД, які CORE видає лише готовому модулю, тож модуль ніколи не активувався.
- Оновлено контракт модулів (`docs/architecture/contracts/module_contract.md`); тести `tests/test_application_modules_host.py`, `tests/test_role_module_routing.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.81
- Команда `тест` запускає лише тести, зачеплені змінами (рішення власника 29.11.2026): `scripts/pytest-affected.py` виконує `pytest -n 8 --dist loadgroup --testmon` (pytest-testmon обирає тести, чий виконуваний Python-код змінився), а якщо змінено будь-що, крім `.py` і документації (YAML, Dockerfile, workflow, shell, web, config), — повний набір. Повний набір для SHA виконує CI після push; `реліз` і далі з повним локальним `pytest`.
- Залежність `pytest-testmon==2.4.1` у `requirements-dev.txt`; дані `.testmondata` не комітяться.
- Оновлено AGENTS.md §2.1, §2.6.1, §2.9, §2.19 і `docs/testing.md`; тест `tests/test_pytest_affected.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.80
- Redis: production-сервіс знову стає healthy (а з ним і CORE, чий `/api/health/control` перевіряє Redis) — з 0.0.4.71 (#553 C, hardening `cap_drop: ALL`) `redis-server` запускався від root без DAC-прав і не міг створити `/data/appendonlydir`. Тепер Redis стартує через `docker-entrypoint.sh` образу й працює від користувача `redis`; конфіг із паролем передається йому (`chown`, права 0600); додано capability `DAC_READ_SEARCH` (лише читання/обхід каталогів), щоб entrypoint проходив `appendonlydir` після перезапуску. Перевірено нову інсталяцію, перезапуск і оновлення з даними, створеними root у старих версіях.
- Тест `tests/test_redis_compose_hardening.py`: конфігурація сервісу та реальний запуск і перезапуск Redis із тим самим hardening.

## ПРАВИЛЬНА НАЗВА: 0.0.4.79
- GitHub Cleanup: окрім релізів, лишаються лише запуски workflow трьох залишених зелених релізів і новіших, ще не випущених commit (для release gate); усі запуски старіших версій видаляються, зокрема успішні (CI, Browser E2E, Vertep Release, Graph Update тощо) — рішення власника 29.11.2026. Серед залишених запусків невдалі, як і раніше, видаляються, крім найновішого запуску кожного workflow.
- GitHub Cleanup: реліз, перевірки якого ще виконуються (реліз у роботі), не рахується серед трьох і не видаляється — після завершення лишається 3 + 1 до наступного очищення.
- Тести `tests/test_github_cleanup.py` оновлено.

## ПРАВИЛЬНА НАЗВА: 0.0.4.78
- Реліз: перед збиранням GPU-образів (`comfyui`, `comfyui-amd`, `musetalk`, `lora-trainer`) release workflow звільняє місце на GitHub-runner (Android SDK, .NET, GHC, CodeQL, boost, swift, невикористані Docker-образи). Реліз 0.0.4.77 не опубліковано: образ `comfyui-amd` (ROCm/PyTorch, у релізах з 0.0.4.71) падав з `no space left on device`.
- Monitoring: Grafana на новій інсталяції знову стартує — з 0.0.4.71 (#553 AC11) `GF_DATABASE_MAX_OPEN_CONN=1` блокував міграції Grafana 12 на свіжій SQLite-базі (міграції тримають lock на одному з'єднанні й мігрують на іншому), Grafana не ставала healthy. Тепер два з'єднання (WAL і retries лишаються); тест AC11 чекає завантаження provisioning і перевіряє відсутність `max-retries-reached` замість будь-якого штатного повідомлення «Database locked, sleeping then retrying».

## ПРАВИЛЬНА НАЗВА: 0.0.4.77
- GitHub Cleanup: залишаються лише три найновіші повністю зелені релізи Vertep (CI, Browser E2E і Vertep Release успішні для коміту тегу); останній реліз лишається лише якщо він теж зелений (рішення власника 29.11.2026). Без жодного зеленого релізу нічого не видаляється. Раніше лишався останній реліз плюс три попередні зелені — чотири.
- Тести: виправлено нестабільний `test_b21_apply_provider_config_refreshes_cached_compute_provider` (через нього впав реліз 0.0.4.75) — `tests/test_module_worker_route.py`, `tests/test_issues_404_414_416_followup.py` і `tests/test_issue_404_worker_scheduler.py` підміняли метод на спільному lazy-proxy `providers`, і після тесту підміна лишалася назавжди; тепер підміняється метод реєстру.
- Тести `tests/test_github_cleanup.py` оновлено під нове правило.

## ПРАВИЛЬНА НАЗВА: 0.0.4.76
- Реальні тести: реєстр відкритих `ir` Issues (`IR_COVERAGE` у `scripts/qualify_infrastructure.py`) звірено з GitHub 29.11.2026 — закриті #441 і #442 замінено наступниками #560 (GPU) і #559 (NOGPU); сценарії S01, S04, S05, S06 (#35/AC1–3, AC5) прив'язано до #559, S03 (#34/AC3) — до #560. Job CI `open-ir-catalog` (`--check-open-ir`) падав через цю розбіжність.
- Тести `tests/test_real_tests.py` і `docs/testing.md` оновлено під новий реєстр.

## ПРАВИЛЬНА НАЗВА: 0.0.4.75
- Безпека (#558, i.0.0.5.58): регресійний тест `tests/test_issue_558_public_setup.py` фіксує контракт публічного `GET /api/setup` після First Run — лише `configured` і `selected_role`, без `password_hash` (незалежно від формату хешу), `administrator`, `installation_id`, `core_url`, `web_domain`, `ai_backend`; публічні `/api/health*`, `/api/setup/health`, `/status`, `/openapi.json` і `installation-manifest` не розкривають хешів, manifest для адміністратора зберігає фільтрацію, чиста інсталяція віддає `configured:false` як раніше. Саме виправлення — у 0.0.4.71 (#553 A1).
- **Рекомендація:** на інсталяціях до 0.0.4.71, де порт `:8443` був доступний ненадійній мережі, після оновлення змініть пароль адміністратора — раніше його хеш віддавався без автентифікації.
- Документація (#557, i.0.0.5.57): у `docs/testing.md` розділ «Playwright: локальний запуск і CI» — встановлення Python Playwright і браузера, структура тестів VERTEP, LAB і `web-v2`, локальний запуск і workflow `browser-e2e.yml`, `playwright.yml`, `ci.yml`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.74
- Web UI: сторінка завдання `/jobs/<id>` знову відкривається — з 0.0.4.71 (#553 A2) автентифікацію вмикав увесь префікс `/jobs/`, і без сесії сервер віддавав «Authentication required» замість SPA (через це падали 9 тестів Browser E2E). Тепер під `/jobs/` публічна лише сама сторінка `/jobs/<id>`, усі інші шляхи, зокрема `/jobs/{id}/files/...`, вимагають автентифікації.
- Тести: `tests/test_issue_553_block_a.py` перевіряє, що `/jobs/<id>` доступна без сесії, а `/jobs/<id>/other` і файли job — ні.

## ПРАВИЛЬНА НАЗВА: 0.0.4.73
- Тести: `tests/test_mpt_process_lifecycle.py` налаштовує канал YouTube бренду з власним токеном через новий формат `_allow_channels` (після прибирання глобальних облікових даних у 0.0.4.72 job CI `moneyprinter-pinned-lifecycle` падав з `AttributeError`).
- Документація: архівний звіт #122 (retirement trace щодо MoneyPrinterTurbo) перенесено з `reports/issue-122` у `docs/archive/issue-122`, оновлено посилання в тесті, прикладі команди й `docs/archive/README.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.72
- Публікація: загальних (глобальних) облікових даних платформ для каналів більше немає — канали є лише в брендів, канал публікує тільки з власним токеном, інакше публікацію заблоковано (рішення власника 28.11.2026). Прибрано режим `global` у `core/channel_secrets.py` (у 0.0.4.71 він вмикався сам, якщо існував будь-який глобальний секрет), поле `use_global_credentials` в API облікових даних каналу та перемикач у Web UI; OAuth-токени задачі публікації зберігаються лише під ключем каналу.
- Тести: `tests/test_publishing_module_e2e.py`, `tests/test_delivery_process_acceptance.py`, `tests/conftest.py`, Playwright `issue-502-channel-credentials.spec.ts`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.71
- Безпека встановлення (#553, блок A): setup не віддає хеш пароля й мінімізує вивід після налаштування; файли старих job вимагають автентифікації й обмежені брендом; вікно повторної видачі реєстрації вузла й очищення після self-test/ротації; ключ резервних копій після підтвердження — лише з паролем адміністратора та записом в аудит; proxy і ComfyUI не монтують секрети хоста; валідація домену Web UI і некоректного `Content-Length`; модератор не бачить діагностики адміністратора й job інших брендів; proxy блокує API docs, OpenAPI без дубльованих `operationId`.
- Надійність виконання (#553, блок B): маршрути секретів задачі доходять до авторизації воркера; вторинні запити воркера CORE — через локальний JWT і TLS; тимчасова помилка публікації відкочує журнал, контейнер Publisher повертає оновлений OAuth при помилці завантаження; провайдери обчислень і `execute_image` приймають референси; роль core дозволяє assembly з увімкненим moneyprinter; CRL оновлюється при реєстрації в PostgreSQL і записується потокобезпечно; блокуючий I/O винесено з async-маршрутів і watchdog; executors і self-test воркера — через provider layer; затверджений narration читає voiceover; черговість `core/turns.py` пропускає неготові вузли; блокування dispatcher і claim під час асинхронної збірки.
- Оновлення та релізи (#553, блок C): Update Manager завантажує підписаний пакет для вбудованого модуля тієї ж версії; `vertep rollback` охоплює всі виділені ролі й повний CORE, readiness через `/api/health/ready`; класифікація компонентів не губить `.github`; bootstrap перевіряє SHA256 дзеркала та відмовляється від підміненого `bootstrap-lab.sh`, runtime bundle містить LAB; Web UI заблоковано в lifecycle/API модулів, пагінація джерел; посилено release workflow і ComfyUI для AMD; compose hardening і Web UI без root; атомарне застосування розгортання з відкатом і правами 0600, бекап прибирає залишки.
- LAB і бекапи (#553, блок D): gate і гранти R5, налаштування й виклики моделі без гонок за `os.environ`; identity обробляє HTTP-помилки й строк кешованого ключа, owner token порівнюється через `compare_digest`; доступність бекапів, публікація й опитування каталогу в Web UI.
- Голос: CORE більше не застосовує власний `TTS_PROVIDER` до віддаленого voice-вузла — `speech_synthesis` прибирається лише за конфігурацією самого вузла (через це впав Browser E2E 0.0.4.70); HTTP-провайдер TTS (`HttpTTSProvider`) для провайдерного шару воркера.
- Тести `tests/test_issue_553_block_a.py`–`block_d.py`, оновлено `tests/test_bootstrap_install_target.py` і Playwright-специфікації Web UI.

## ПРАВИЛЬНА НАЗВА: 0.0.4.70
- LAB (#546): образ оцінювання `deploy/lab/Dockerfile.eval` знову збирається (компонентний реліз `lab.0.0.4.41` для 0.0.4.69 упав): Node 22 і `promptfoo 0.126.0` (0.103.5 падав з `ZodError` через нові транзитивні залежності), `HOME=/tmp` для користувача 10001 (promptfoo писав у `/nonexistent`), `transformers<5` для `lm-eval 0.4.7` (`AutoModelForVision2Seq` прибрано в transformers 5).

## ПРАВИЛЬНА НАЗВА: 0.0.4.69
- Стабілізація встановлення (#553): валідний WAV від TTS і health бекапів (AC1–AC2); startup-recovery без повторного розгортання, операції оновлення з Web UI в журналі, readiness дренажу прив'язана до поточної операції (AC3–AC4); звичайні GET налаштувань і рекомендацій модулів не роблять мережевих probe — живе оновлення лише з `?probe=true`/`?refresh=true` (`core/read_cache.py`, AC5); статичний режим workflow на чистій інсталяції (AC6–AC7, AC11); заголовки безпеки й HSTS для Web UI (`deploy/proxy.conf*`, `docker/web-ui/nginx.conf`, AC8); одна політика паролів для First Run і `/api/security/check` (AC9); ComfyUI не перевіряється на вузлі без ролі gpu (AC10). Тести `tests/test_issue_553_*.py`.
- Відновлення з копії (#555): готовність після restore чекає свіжого heartbeat воркера, а не падає в EMERGENCY через прострочений heartbeat зі старого знімка; heartbeat дозволено під час RECOVERING (`core/api/auth.py`, `tests/test_backup_restore_heartbeat_555.py`).
- Безпека сесій (#556): активні сесії користувача відкликаються при видаленні облікового запису, пониженні ролі чи зміні пароля (`core/security.py`, `core/api/users.py`, `tests/test_session_revocation_556.py`).
- LAB (#546): оцінювання моделей — в окремому образі `deploy/lab/Dockerfile.eval`; оновлено compose і `bootstrap-lab.sh`, документацію `docs/lab.md`.
- Компонентні релізи: запуск без змін між base і head (наприклад, ручний з base = поточний commit) тепер завершується помилкою, а не зеленим «порожнім» run (`.github/workflows/component-release.yml`, `tests/test_components.py`); оновлено класифікацію (`scripts/component-release.py`, `core/components.py`, `config/components.json`).
- Новий щотижневий workflow «GitHub Cleanup» (понеділок 00:00 за Києвом): видаляє workflow runs, що не пройшли, крім найновішого run кожного workflow, і залишає 4 релізи Vertep — останній і три попередні, повністю зелені (CI, Browser E2E, Vertep Release); Git-теги видалених релізів зберігаються (`.github/workflows/github-cleanup.yml`, `scripts/github-cleanup.py`, `tests/test_github_cleanup.py`).
- Тести: `test_sidebar_settings_order` враховує `moduleItems` як `computed` після змін навігації #554 (CI 0.0.4.68 падав на ньому).
- Документація: компонентні релізи, UpdateManager, snapshots і retention у `docs/update-system.md`; контракт модуля; правила стислості відповідей в `AGENTS.md`.
- Оновлення модулів (#553 AC5): кеш рекомендацій тепер зберігається між запитами (раніше кожен GET створював новий `ModuleSources` і повертав порожній список), скидається після нового закріплення джерела; панель «Оновлення» повторює запит, поки CORE оновлює кеш. Тести TTS використовують справжній WAV, `publishers` визнано локальним пакетом образу CORE.

## ПРАВИЛЬНА НАЗВА: 0.0.4.68
- LAB (#546): оцінювання моделей у bubblewrap винесено в окремий контейнер `lab-eval` (профіль `eval`, запуск лише на вимогу): без секретів, без стану LAB (власний том `lab-eval-state`), без портів, `cap_drop: ALL`, `read_only`, `no-new-privileges`; лише він працює без профілів seccomp/AppArmor. `lab-control` і `lab-executor` повернуто до стандартних профілів Docker (`deploy/lab/docker-compose.yml`, `deploy/lab/docker-compose.web.yml`, `deploy/lab/Dockerfile`, тест `tests/test_lab_eval_546.py`).
- LAB: `deploy/lab/docker-compose.yml` знову проходить `docker compose config` — ліміт процесів `lab-sandbox` (64) перенесено з `pids_limit` у `deploy.resources.limits.pids`, бо новий Docker Compose відхиляв обидва поля разом.
- Компонентні релізи: lab 0.0.4.41.

## ПРАВИЛЬНА НАЗВА: 0.0.4.67
- Безпека LAB (#491): для закріпленого самопідписаного сертифіката CORE перевірка імені хоста більше не вимикається — ім'я звіряється з тим, що записане в самому сертифікаті (`lab/tls.py`, тести `tests/test_lab_tls_pinned_core.py`).
- Безпека БД модулів: PostgreSQL приєднується до мережі модуля лише після того, як `pg_hba.conf` дозволяє з підмережі модуля вхід тільки його власній ролі й відхиляє всі інші, включно з власником CORE; невалідні правила відкочуються, і PostgreSQL до мережі не приєднується (`scripts/apply-deployment.py`, тести `tests/test_application_modules_host.py`).
- Web UI (#554): спільний стан навігації `NavigationStateService` — меню модулів, «Бекапи» й «Лабораторія» оновлюються одразу після активації/деактивації модуля чи підключення LAB, без очікування 30-секундного опитування (`sidebar.component.ts`, `v3-sidebar.component.ts`, `module-management.component.ts`, `system-info.section.ts`).
- Web UI 3.0: підсвічування пунктів меню для сторінок-псевдонімів (черга, здоров'я, алерти, журнали, workflows); заголовок сторінки модуля в шапці; модератор бачить «Шаблони обробки» без адміністративних вкладок конвеєра; посилання `tab=publishing` веде до облікових даних платформ у «Брендах», а без модуля Brands — до «Інтеграцій» (`v3-navbar.component.ts`, `v3-pipeline-workspace.component.ts`, `v3-settings-workspace.component.ts`, `ui-version.service.ts`, `v3.routes.ts`, E2E `web-v2/tests/issue-536-web-v3.spec.ts`).
- Експорт сторіборду (#550): для активної версії зображення, відео й аудіо сцен беруться з артефактів фактичних сцен виконання (`scene-NNN`), а не лише з полів сторіборду — у production-конвеєрі експорт був порожнім (`core/module/gateway.py`, тест `tests/test_storyboard_otio_550.py`).
- Реліз: образи `stt`, `lora-trainer`, `musetalk` збираються release workflow, потрапляють у manifest і підставляються bootstrap/оновленням з закріпленим digest (`.github/workflows/release.yml`, `bootstrap.sh`, `scripts/update-runtime-env.py`, `scripts/qualify-release.py`; також `moneyprinter` в оновленні середовища).
- LAB (#546): контейнер керування працює від непривілейованого користувача `10001`; оцінювання моделей у bubblewrap використовує `--unshare-user-try`, для чого контейнерам LAB вимкнено профілі seccomp/AppArmor при `cap_drop: ALL` і `no-new-privileges` (`deploy/lab/Dockerfile`, `deploy/lab/docker-compose*.yml`, `lab/eval_network.py`).
- Документація: матриця «Контракт → Код → Тест» для Character Knowledge & Memory K0 (`docs/character-knowledge-k0-matrix.md`).
- Компонентні релізи: web-ui 0.0.4.39, lab 0.0.4.40.

## ПРАВИЛЬНА НАЗВА: 0.0.4.66
- LAB (#491 L2): панель лабораторії відкривається всередині Vertep у рамці — `GET /api/lab/frame` видає адміністратору адресу панелі з короткоживучим підписаним твердженням (`core/api/users.py`), сторінка «Лабораторія» вбудовує її з посиланням «Відкрити окремо» (`web-v2/src/app/lab/lab-entry.component.ts`); панель LAB дозволяє рамку лише собі й підключеному Vertep (`frame-ancestors` з `LAB_VERTEP_URL`, `deploy/lab/Dockerfile.web`, `deploy/lab/web/nginx.conf`, `deploy/lab/docker-compose.web.yml`).
- LAB: запити до CORE з закріпленим самопідписаним сертифікатом CORE (виданим при підключенні) більше не падають через невідповідність імені хоста — для саме цього сертифіката перевіряється лише він сам, справжній CA зберігає перевірку імені (`lab/tls.py`, `lab/gpu_lease.py`, `lab/identity.py`, `lab/role_service.py`, тест `tests/test_lab_tls_pinned_core.py`).
- Модулі на CORE: образ Персонажів копіює `knowledge_logic.py` (контейнер падав при старті); перевірка здоров'я Брендів і Моніторингу виконується через Python замість відсутнього в образі `wget`; `/health` Моніторингу відповідає `"ready": true`, без чого воркер не активував модуль (`modules/*/Dockerfile`, `modules/monitoring/monitoring_module.py`, тест `tests/test_module_images_ship_their_code.py`).
- Модулі з власною схемою БД: PostgreSQL підключається до мережі модуля під іменем `postgres` (`scripts/apply-deployment.py`); адреса БД для модуля визначається і з DSN формату `host=… port=…` (`core/module/gateway.py`).
- Bootstrap: на WSL/GPU-PV `nvidia-smi` у сховищі драйверів отримує права 0755, інакше воркер у контейнері не бачив GPU (`bootstrap.sh`).
- Web UI 3.0: публічна адреса Vertep — у «Налаштування → Загальне», спільні облікові дані платформ — на сторінці «Бренди»; вкладка «Інтеграції» їх більше не містить (`publishing.section.ts`, `v3-brands.component.ts`, `v3-settings-workspace.component.ts`); спільний контент бренду без списку не ламає сторінку (`brand-shared-content.component.ts`).
- Компонентні релізи: brands 0.0.4.17, characters 0.0.4.19, monitoring 0.0.4.17, lab 0.0.4.39, web-ui 0.0.4.38.

## ПРАВИЛЬНА НАЗВА: 0.0.4.65
- Безпека підключення LAB (#491): сертифікат панелі лабораторії підписує окремий CA «Vertep LAB Panel CA» (`config/pki/lab-panel-ca.*`, створюється автоматично), а не CA встановлення, який вузли отримують для перевірки CORE — інакше лабораторія з таким сертифікатом могла б видати себе за CORE перед вузлами (`core/lab_connection.py`, тест `tests/test_lab_connection_491.py`).

## ПРАВИЛЬНА НАЗВА: 0.0.4.64
- Модулі на CORE: модулі, вбудовані в реліз (Бренди, Персонажі, Моніторинг, Сторіборд), тепер запускаються системним виконавцем — у 0.0.4.63 воркер мовчки відкидав їхні пакети без підпису. CORE віддає маніфест свого релізу (`core/module/gateway.py`), воркер бере маніфест зі свого релізу й журналює відмови (`worker/application_supervisor.py`), хост бере маніфест і закріплений образ лише з підписаного runtime bundle `runtime/module-manifests.json`, а копію з запиту воркера ігнорує (`scripts/apply-deployment.py`, `scripts/build-runtime-bundle.py`, крок у `publish-release` `.github/workflows/release.yml`).
- LAB (#491): підключення лабораторії до Vertep одноразовою командою з «Налаштування → Система → Підключити лабораторію» — bootstrap перевіряє відбиток сертифіката CORE, ключ панелі створюється на VM, CORE підписує сертифікат панелі своїм CA лише на хост адреси панелі, видає токен GPU-оренди й запам'ятовує адресу панелі; адреса Vertep, адреса оренди і CA CORE записуються автоматично; «Відключити лабораторію» відкликає доступ (`core/lab_connection.py`, `/api/lab/connection-token`, `/api/lab/connect`, `/api/lab/connection`, `core/api/lab_lease.py`, `core/api/auth.py`, `bootstrap-lab.sh`, `web-v2/src/app/settings/sections/system-info.section.ts`). Bootstrap LAB більше не просить замінювати сертифікат вручну і не друкує токен власника.
- Bootstrap: ключі apt-репозиторіїв NVIDIA Container Toolkit і ROCm записуються з правами 0644 (`gpg --batch --yes`), бо через `umask 077` apt відкидав репозиторій як непідписаний (`bootstrap.sh`, `tests/test_bootstrap_apt_keyrings.py`).
- Медіаоперації (#548, #551): додаткові задачі LoRA та lip-sync для наявного Job із власною чергою, перевіркою референсів і контракту голосу та імпортом результату (`core/api/media_operations.py`, `core/api/tasks.py`, `core/api/task_results.py`, `core/models.py`, `core/runtime.py`, `worker/service.py`, `worker/role_executor.py`); MuseTalk на закріпленому commit і CUDA 11.8, GPU для `lora-trainer`/`musetalk` у `deploy/docker-compose.nvidia.yml`.
- LAB: обов'язковий контракт задачі з 4 пунктів (`lab/task_contract.md`, `lab/task_contract.py`; перевірка в `lab/orchestrator.py`, CLI й API, `AGENTS.md` §4.6, `docs/lab.md`); оцінювання моделей у приватному мережевому просторі з одним endpoint моделі (`lab/eval_network.py`, `lab/eval_runner.py`).
- Інше: експорт OTIO (`modules/storyboard/otio_export.py`), шаблони Wan2.2 14B, коди й переклади нових помилок API (`core/api_error_codes.json`, `web-v2/src/app/core/i18n/api-errors.ts`).
- Компонентні релізи: lab 0.0.4.38, web-ui 0.0.4.37, storyboard 0.0.4.19.

## ПРАВИЛЬНА НАЗВА: 0.0.4.63
- Безпека запуску модулів на CORE: системний виконавець не обробляє запит, якщо каталог `config/application-modules/` або `request.json` є символьним посиланням, і пише `state.json` через ексклюзивний тимчасовий файл з непередбачуваним ім'ям і правами 0600, замінюючи підкладене посилання, а не пишучи крізь нього (`scripts/apply-deployment.py`, тест `tests/test_application_modules_host.py`).
- CI: залежності модуля Storyboard (`opentimelineio` для експорту OTIO #550) встановлюються разом із тестовими (`requirements-dev.txt`) — workflow «Component releases» 0.0.4.62 упав на `ModuleNotFoundError: opentimelineio`.
- Bootstrap: NVIDIA GPU на віртуальній машині Hyper-V з GPU-P (GPU-PV) тепер виявляється — за пристроєм `/dev/dxg` і `nvidia-smi` з драйвера хоста в `/usr/lib/wsl/lib` (PCI-пристрій там Microsoft `0x1414`, а не `0x10de`); версія CUDA читається і з рядка `CUDA UMD Version`; на GPU-P bootstrap не встановлює власний драйвер через `ubuntu-drivers`, а зупиняється з поясненням. Виправлено хибне виявлення AMD: `lspci | grep 'AMD|ATI'` знаходив «ati» у «Corporation» (Microsoft, Intel) — тепер перевіряються лише відеопристрої й цілі слова (`bootstrap.sh`, тест `tests/test_bootstrap_gpu_detection.py`).

## ПРАВИЛЬНА НАЗВА: 0.0.4.62
- Модулі на CORE: контейнери application-модулів (Бренди, Персонажі, Моніторинг, Сторіборд) запускає системний виконавець хоста, а не воркер без доступу до Docker. Воркер у режимі `VERTEP_APPLICATION_MODULES=host` пише запит `config/application-modules/request.json` (підписаний пакет і токен модуля, 0600) і звітує стан зі `state.json` (`worker/application_supervisor.py`); `vertep-deployment.path` реагує на запит, `scripts/apply-deployment.py` повторно перевіряє підпис пакета власним ключем довіри хоста, запускає ізольований контейнер без порту хоста й підключає до мережі модуля лише CORE (alias `core`) і воркер; повтор через 5 хв, якщо модуль не готовий; після розгортання ролей мережі модулів відновлюються. Runtime bundle несе ключ довіри (`runtime/module-trust/publishers.json`) і `worker/application_container.py`; production compose вмикає режим `host` (`deploy/docker-compose.yml`, `installer/vertep-deployment.path`, `scripts/build-runtime-bundle.py`, `worker/application_container.py`, `tests/test_application_modules_host.py`).
- Web UI: на кроці перевірки майстра першого запуску кожна вибрана служба показує смугу прогресу з етапом розгортання (очікування, підготовка, завантаження образів, запуск, перевірка) замість «Помилка» під час розгортання; у картці модуля — смуга п'яти кроків до активації, каталог оновлюється сам, поки вузол запускає модуль (`web-v2/src/app/setup/`, `web-v2/src/app/modules/module-management.component.ts`, переклади `en.ts`, Playwright-тести).
- TTS (#540): гібридний runtime Piper uk_UA (основний) + espeak-ng (запасний) у контейнері `tts` (`services/tts_service.py`, `docker/tts/Dockerfile`, `adapters/providers/tts_backends.py`).
- Video (#542): шаблони ComfyUI Wan2.2 TI2V-5B і 14B (`workflows/video/wan22-*.json`), перелік вузлів Wan2.2 в inventory образів ComfyUI NVIDIA/AMD, мінімальна VRAM задачі береться з шаблону (`workflow_min_vram_mb` у `core/workflows.py`, `core/api/jobs.py`), моделі Wan2.2 як плейсхолдери (`adapters/comfyui.py`); Dispatcher знає capabilities `speech_recognition`, `lora_training`, `avatar_lipsync` і типову VRAM для lip-sync (`core/dispatcher.py`).
- STT (#544): локальний сервіс розпізнавання мовлення на faster-whisper (`services/stt_service.py`, `docker/stt/`, `adapters/providers/stt_backends.py`).
- LAB Eval (#546): ізольовані запуски Promptfoo та lm-evaluation-harness без телеметрії й платних ключів (`lab/eval_runner.py`, `lab/eval_configs/`, `lab/cli.py`, `lab/reports.py`).
- LoRA (#548): пайплайн навчання LoRA персонажів через ostris/ai-toolkit з allowlist комерційно дозволених базових моделей (`adapters/lora_training.py`, `services/lora_trainer_service.py`, `docker/lora-trainer/`).
- Storyboard (#550): експорт таймлайнів у OpenTimelineIO (`modules/storyboard/otio_export.py`, `modules/storyboard/storyboard_module.py`).
- Lip-sync (#551): анімація аватара на MuseTalk (`services/musetalk_service.py`, `docker/musetalk/`, `adapters/providers/lipsync_backends.py`); нові служби й provider-інтерфейси в `deploy/docker-compose.yml`, `adapters/providers/`, `worker/role_executor.py`.
- Виправлення для #540/#544/#551: повна самоперевірка (`POST /api/system/test`) зіставляє нові провайдери STT і lip-sync із ролями voice і gpu, як TTS і image/video, і не вважає їх збоєм, коли ці ролі перевірено (`core/api/system.py`); `pip install` в образі TTS записано одним рядком для перевірки залежностей образу (`docker/tts/Dockerfile`); у майстрі перевірки Docker, PostgreSQL, Redis і API CORE не маскуються етапом розгортання — їхня помилка видна одразу.
- Компонентні релізи: storyboard 0.0.4.18, lab 0.0.4.37, web-ui 0.0.4.36.

## ПРАВИЛЬНА НАЗВА: 0.0.4.61
- Компонентні релізи: підвищено версії модулів, змінених у 0.0.4.60, щоб workflow «Component releases» випустив їх без колізії тегів — Publisher 0.0.3.96 (`modules/publisher/manifest.yaml`, `modules/publisher/app/manifest.yaml`), web-ui 0.0.4.35 (`modules/web-ui/manifest.yaml`).

## ПРАВИЛЬНА НАЗВА: 0.0.4.60
- Publisher (#538): перевірка `configured()` у `publishers/runner.py` виконується з per-task секретами CORE (`use_task_secrets`), тож віддалена Publisher Node без `DATABASE_URL` і env-токенів більше не повертає хибне `NOT_CONFIGURED`; TikTok (`publishers/tiktok/__init__.py`) опитує `status/fetch/` до фінального статусу — `FAILED` не позначається як `PUBLISHED`, а перевищення таймауту фіксується як невідомий результат без повторного завантаження; `POST /api/jobs/{job_id}/publish` не ставить повторно в чергу канали, вже опубліковані для активної версії відео (`core/api/jobs.py`).
- GPU/Dispatcher (#538): `image_storyboard_result` перевіряє власника й активний lease і повертає `409` при невідповідності (`core/api/task_results.py`, код помилки в `core/api_error_codes.json` та переклад у `web-v2/src/app/core/i18n/api-errors.ts`); воркер звітує `vram_mb`/`free_vram_mb` найбільшої окремої GPU замість суми і передає список `gpus` (`worker/service.py`); перевірка outbound-only розбирає Compose як YAML — inline, багаторядковий блок `ports:` і long-syntax `published:` (`core/outbound_only.py`); очищення тимчасових файлів прибирає застарілі `*.part`/`*.part.<ext>`, не чіпаючи свіжих і нумерованих частин бекапу (`core/maintenance.py`).
- ComfyUI AMD (#538): `docker/comfyui-amd/Dockerfile` вирівняно з NVIDIA — закріплені commit ComfyUI, `ComfyUI-VideoHelperSuite` і `ComfyUI_IPAdapter_plus` з перевіркою pin, усі три в `runtime-inventory.json` і спільний `entrypoint.sh`, що публікує звіт у `/data/runtime-report`.
- TTS (#538): `PiperProvider` використовує стандартний HTTP API Piper — `POST /` з JSON (`speaker_id`/`speaker`) замість `GET /synthesize` (`adapters/providers/tts_backends.py`).
- Release workflow: перевірка кількості закріплених образів модулів відповідає матриці (4), тест звіряє її з кількістю модулів у матриці (`.github/workflows/release.yml`, `tests/test_release_module_images.py`).

## ПРАВИЛЬНА НАЗВА: 0.0.4.59
- Workflow ComfyUI (#526): уніфіковано валідацію плейсхолдерів із єдиним джерелом правди в `adapters/comfyui.py` (`core/workflows.py`, `adapters/providers/compute_backends.py`), додано облік автоматичного використання `ip-adapter.json` та захист від видалення (`409 WORKFLOW_IN_USE`, `force=true`), видалено тестові файли `workflows/image/test_persist.json` і `workflows/image/test.json.meta.json`, додано 8 готових шаблонів у `workflows/{image,video,character}/` і тести `tests/test_workflows_526.py`.
- Єдиний модуль публікації (`publisher`): об'єднано колишні модулі `publishing` і `publisher` в один модуль `publisher` — перенесено навігацію `/published`, `ui/index.html`, `/publications`, `/publications/{job_id}/publish` і права `publishing.read`/`publishing.publish` у `modules/publisher/`, видалено дубль `modules/publishing/`, приховано старі записи `state/publishing.json` у каталозі, оновлено `core/module/`, `config/components.json`, `config/component-transition.json`, `.github/workflows/release.yml`, `modules/web-ui/` і тести. Publisher — 0.0.3.95.
- Розгортання ролей і налаштування: у `scripts/apply-deployment.py` `docker compose pull` виконується з `--policy missing` і повторними спробами при тимчасових мережевих збоях, а legacy-міграція на хості використовує `<root>/storage` замість read-only `/data`; виправлено втрату явно обраної ролі `text` у `core/api/setup.py`, fallback версії в `core/first_run.py` та захист `prepareCore()` у `web-v2/src/app/modules/module-management.component.ts`.
- Web UI v3: виправлено збереження префікса `/v3` у внутрішній навігації (зокрема «Черга виконання» в `/v3/jobs`, деталі завдань/воркерів, публікації, алерти, логи, налаштування) та оновлено `web-v2/tests/issue-536-web-v3.spec.ts`. web-ui — 0.0.4.34.
- Знання та пам'ять персонажів (#506): додано `Job.voice_knowledge_snapshot` і fail-closed перевірку прав знань перед постановкою TTS-завдань (`core/api/job_helpers/{tts,dispatch,scene_tasks}.py`, `core/knowledge_context.py`, `core/models.py`), перевірку прав при `claim` задачі публікації (`core/api/tasks.py`) і при перезапуску (`core/api/jobs.py`, `core/pipeline.py`), розширено `tests/test_character_knowledge_506.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.58
- Знання та пам'ять персонажів (#506, K1–K5): у модулі Characters додано ізольовану бібліотеку джерел (версії, SHA256, походження, права/карантин `unverified`, RBAC, backup/restore у схемі `mod_characters`, міграція `m002_knowledge_memory`), risk-based approval та версіоновані політики, миттєвий revoke/block/correct/delete/restore з інвалідацією кешу та інцидентами, Gateway Context API (`script_agent`/`storyboard`/`voice`, гібридний пошук, token budget, snapshot pinning), версіонований канон, ізольовані альтернативні таймлайни, перенесення подій із перевіркою конфліктів та міграцію канону. Characters — 0.0.4.18.
- Worker (#506, K2): додано детерміновану екстракцію `knowledge_extract` у Text Worker (text/markdown/HTML/DOCX із захистом від XXE та zip-bomb/PDF), Unicode-санітизацію, блокуючий prompt-injection scan, page-mapped chunking та опціональний український OCR.
- CORE (#506, K4–K5, fail-closed): додано клієнт `core/knowledge_context.py`, прив'язку незмінного `Job.knowledge_snapshot` у генерації сценарію та розкадровки, перевірку прав при rerun (`409`), legal/critical hold при публікації (`409`), fail-closed (`503`) при недоступності перевірки прав зі збереженням безпечного перегляду; додано коди помилок у `core/api_error_codes.json` та uk/en переклади в `web-v2/src/app/core/i18n/api-errors.ts`. web-ui — 0.0.4.33.
- Перевірка готовності CORE: у `core/health_checks.py` локальний керований Ollama (без зовнішнього URL) вимагається для завершеної інсталяції лише тоді, коли сервіс `ollama` присутній у застосованому `deployment-plan.json`; додано тести в `tests/test_environment_readiness.py`.
- Тести: стабілізовано браузерний тест Бібліотеки сценаріїв (#508, усунуто фонові `401` при перемиканні сесії в `tests/test_scenario_library_508.py`), додано набір тестів `tests/test_character_knowledge_506.py` (K1–K5, сценарій Діда Самогонщика на синтетичних дозволених джерелах, український OCR, fail-closed) та оновлено `tests/test_characters_lifecycle_e2e.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.57
- Коди помилок API (#508): додано 15 відсутніх кодів помилок для `HTTPException` із `core/api/jobs.py` та `core/module/gateway.py` у `core/api_error_codes.json` і їхні uk/en переклади в `web-v2/src/app/core/i18n/api-errors.ts` (виправлення `test_every_api_error_message_has_a_code` у CI 0.0.4.56). web-ui — 0.0.4.32.

## ПРАВИЛЬНА НАЗВА: 0.0.4.56
- Web UI v3 (#536): додано lazy-loaded світлий «паперовий» дизайн-шар `web-v2/src/app/v3/` під `/v3/...` зі спільним `core/`, кнопкою-перемикачем `v2 ↔ v3` у header/navbar (збереження вибору в `localStorage` і двосторонній мапінг маршрутів та deep-links), реорганізованим меню `V3Layout` (RBAC, динамічні модулі `modulesApi.navigation()`, Лабораторія, fallback неперенесених сторінок усередині `V3Layout`), базовими примітивами `v3/ui/` (`PaperCard`, `KpiStatCard`, `EntityProfileLayout`, `MembersListCard`, `TabbedWorkspace`), MVP-сторінками (`Dashboard`, `Profile`, `Brands` із блоками «Персонажі бренду» та «Модератори бренду», `Characters`, `Character Detail`), 5 вкладковими розділами (`Завдання і черга`, `Моніторинг`, `Модулі та обслуговування`, `Конвеєр`, `Налаштування`) та Playwright E2E-тестами `issue-536-web-v3.spec.ts`. web-ui — 0.0.4.31.
- Web UI: усунуто дублікат ключа `invalid_character_id` у `web-v2/src/app/core/i18n/api-errors.ts`, що спричиняв помилку збірки після 0.0.4.55.

## ПРАВИЛЬНА НАЗВА: 0.0.4.55
- Безпека (#508): створення Job зі сценарію перевіряє ID персонажа й персонажів сцен за правилом CORE (`SAFE_ID`) до звернення до каталогу персонажів — значення на кшталт `../…` більше не ведуть за його межі; `POST /api/modules/self/storyboards/jobs` перевіряє поля запиту модуля тими самими обмеженнями, що й `POST /api/jobs/from-scenario` (пріоритет, формат, ID), замість падіння з 500.
- Безпека (#508): сторінка Storyboard екранує лапки у значеннях, що підставляються в атрибути полів, — назва локації чи персонажа сцени більше не може вставити власний атрибут (XSS). Storyboard — 0.0.4.17.
- Коди помилок для нових відповідей: `invalid_character_id`, `invalid_scenario_job_request`.
- AGENTS.md §1.8: звіти досліджень, аудитів і аналізів зберігаються лише в `reports/` у корені репозиторію; `/reports` додано в `.gitignore`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.54
- Storyboard (#508): Бібліотека сценаріїв — незалежні сценарії зі сценами, чернетками й незмінними версіями, копіювання, архівування й відновлення, доступ між брендами (поширення), журнал аудиту; дані у власній PostgreSQL-схемі модуля (міграція `m001_initial`). Розкадровки завдань (#501) лишаються у власності CORE. Storyboard — 0.0.4.16.
- CORE (#508): `POST /api/jobs/from-scenario` і `POST /api/modules/self/storyboards/jobs` створюють незалежний Job зі знімка конкретної версії сценарію: перевірка доступу бренду до сценарію й персонажів, перевірка SHA256 знімка, ідемпотентність за `idempotency_key`, походження сценарію в початковій розкадровці; модератор створює Job зі сценарію в межах своїх брендів.
- Обслуговування: очищення тимчасових файлів пропускає `.tmp`, який атомарний запис встиг перейменувати між пошуком і перевіркою; раніше `/api/maintenance/cleanup` міг відповісти 500 (CI 0.0.4.53).
- Тести: бібліотека сценаріїв (модуль, PostgreSQL, Browser E2E), створення Job зі сценарію, очищення тимчасових файлів, що зникли.

## ПРАВИЛЬНА НАЗВА: 0.0.4.53
- Тести: `test_backup_critical_mutations_create_and_restore` підставляє відповідь `GET /api/system/backups/available`; без неї запит ішов на сервер без сесії, пункт «Бекапи» не з'являвся, і Browser E2E 0.0.4.52 падав.

## ПРАВИЛЬНА НАЗВА: 0.0.4.52
- Бекапи: пункт меню й сторінка залежать від того, чи відповідає служба резервних копій (як модуль або як роль), а не від стану модуля — у 0.0.4.51 бекапи, розгорнуті роллю (CI, майстер), зникали з меню, а сторінка не показувала кнопок. Новий `GET /api/system/backups/available` завжди відповідає 200 з `available`; без служби сторінка пише, що служба не запущена, з посиланням на «Модулі». web-ui — 0.0.4.30.
- Тести: доступність служби бекапів; профіль модератора чекає відповіді збереження замість фіксованої паузи (нестабільний Browser E2E 0.0.4.51).

## ПРАВИЛЬНА НАЗВА: 0.0.4.51
- Розгортання ролей: у `node-exporter` (роль monitoring) не було перевірки стану, тому розгортання чекало `healthy` 600 с, відкочувалося й прибирало всі нові служби разом із `worker`; вузол CORE ставав OFFLINE, і модулі не запускалися. Додано перевірку стану; повідомлення про таймаут називає служби, що не стали робочими; тест вимагає перевірку стану для кожної служби ролей.
- Модулі: картка модуля показує кроки по порядку — встановити, «Розмістити тут» (зберігається одразу, замість чекбокса й «Зберегти розміщення»), погодити права, запуск на вузлі, активувати; «Активувати» доступна лише після попередніх кроків і пояснює, чого бракує.
- Налаштування публікації за моделлю каналів брендів (#502): «Публікація» вказує на «Бренди → Канали», спільні облікові дані платформ позначено запасними й показано разом з їхнім станом і «Перепідключити»; «Стан підключень» — лише служби (Ollama, ComfyUI); токен бота керування — у вкладці «Telegram-бот»; «Ключі інтеграцій» — без Telegram-бота й соцмереж.
- Меню: пункт «Бекапи» показується лише з активним модулем «Резервні копії»; без модуля сторінка пояснює причину замість помилки `BACKUP_URL`.
- Безпека: `GET /api/settings/lab-panel` — лише для адміністратора, як `/api/lab/panel`. web-ui — 0.0.4.29.
- Налаштування: адреса LAB на вкладці «Загальне» і перевірка модуля на вкладці «Бекапи» читаються фоновими запитами — відмова більше не перекидає на сторінку входу (Browser E2E 0.0.4.50 падав на `test_settings_shows_user_friendly_system_info`).
- Тести: перевірка стану служб ролей і повідомлення про таймаут, кроки модуля (Playwright і реальний CORE), меню «Бекапи», вкладки публікації й Telegram, відмова фонових запитів налаштувань; тест OAuth-перепідключення — на вкладці «Публікація».

## ПРАВИЛЬНА НАЗВА: 0.0.4.50
- Налаштування → Загальне: поле «Адреса панелі LAB» для необов'язкового підключення окремої лабораторії (#491 L2); адреса зберігається в конфігурації CORE (`lab-panel.json`) і лишається після перезавантаження, `LAB_PANEL_URL` з `.env` — запасне значення. Приймається лише `https://` без логіна, параметрів і фрагмента; змінює тільки адміністратор, зміна записується в аудит. Після збереження з'являється пункт «Лабораторія» і вхід у LAB через Vertep. web-ui — 0.0.4.28.
- API: `GET`/`PUT /api/settings/lab-panel`; `/api/lab/panel` і перевірка адреси повернення для входу в LAB використовують збережену адресу.
- Тести: збереження, перезавантаження, відмова для некоректних адрес і модератора, очищення адреси; сценарій налаштування в Playwright.

## ПРАВИЛЬНА НАЗВА: 0.0.4.49
- Контейнер Publisher: тимчасова копія відео видаляється до відповіді Worker-у, а не після неї; раніше копія могла ще існувати, коли Worker уже отримав результат, і тест контейнера нестабільно падав (Component releases 0.0.4.48). Publisher — 0.0.3.94.

## ПРАВИЛЬНА НАЗВА: 0.0.4.48
- Тести: фікстура тимчасового PostgreSQL зупиняє сервер швидким завершенням (SIGINT, за потреби `kill`) замість SIGTERM, який чекає відключення всіх клієнтів; у Browser E2E 0.0.4.47 сценарій «Персонажі» пройшов, але з'єднання модуля Characters не дало PostgreSQL зупинитися за 30 с (#522).

## ПРАВИЛЬНА НАЗВА: 0.0.4.47
- Модуль Characters: ID нового персонажа перевіряється за тим самим правилом, що й у CORE (`a-z0-9`, `_`, `-`, 2–64 символи); недопустимий ID (`bad id!`, `../x`) відхиляється з 422, і каталог поза бібліотекою персонажів не створюється. Characters — 0.0.4.17.
- Browser E2E: сценарій сторінки «Персонажі» з реальним модулем (`test_characters_browser_rbac.py`) запускається в штатному контурі й перевіряє валідацію ID (#522).
- Тести: відмова модуля для недопустимих ID і крок валідації в браузерному сценарії.

## ПРАВИЛЬНА НАЗВА: 0.0.4.46
- Майстер першого запуску: без виявленого GPU модуль «Зображення та відео» знято й вимкнено, а сервер відхиляє такий вибір із поясненням; раніше невдалий запуск ComfyUI відкочував усі вибрані служби (Ollama, голос, публікація, моніторинг), і завершити налаштування було неможливо. web-ui — 0.0.4.27.
- Майстер першого запуску: крок Health Check показує стан розгортання вибраних служб (очікує, триває, помилка з причиною) і текст відмови сервера замість загального повідомлення.
- `vertep remove`: каталог інсталяції видаляється повністю, включно з вмістом, якого немає в ownership inventory (скопійовані файли, залишки каталогів `core`, `adapters`, `docs`, `agent`); підтверджується перелік записів верхнього рівня, новий вміст після підтвердження лишається й показується як `PARTIAL`, точки монтування блокують видалення.
- Тести: відмова вибору GPU без відеокарти, стан розгортання в Health Check, сценарій майстра без GPU (Playwright), повне видалення невідомого вмісту каталогу інсталяції.

## ПРАВИЛЬНА НАЗВА: 0.0.4.45
- Тести: `test_character_create_and_edit_use_localized_form` перехоплює збереження персонажа разом із параметром `?brand_id=` і перевіряє, що панель передає бренд-власника; у 0.0.4.44 мок не відповідав на новий URL і Browser E2E падав.

## ПРАВИЛЬНА НАЗВА: 0.0.4.44
- Сторінка «Персонажі»: панель передає модулю Characters бренд-власника (`brand_id`) для створення, редагування, видалення, активації, референсів і співпраці — з поля «Власник (бренд)» або бренду персонажа; у 0.0.4.42 ці дії відхилялися модулем (422). web-ui — 0.0.4.26.
- Безпека: logout записує у відкликані сесії лише справжню чинну сесію; підроблений cookie більше не збільшує файл `revoked-sessions.json`.
- Тести: сценарій сторінки «Персонажі» (створення з брендом, перезавантаження, редагування, дубль) перенесено в `test_characters_browser_rbac.py` з реальним модулем; тест legacy-шляху з `test_browser_e2e.py` прибрано (Browser E2E 0.0.4.43); тест відмови для підробленого cookie.

## ПРАВИЛЬНА НАЗВА: 0.0.4.43
- Вузли (#442 D12): воркер заздалегідь оновлює JWT за `worker_secret` через `POST /api/nodes/{id}/token` (лише з клієнтським сертифікатом через proxy), без перезапуску; раніше через 24 год вузол ставав OFFLINE з 401.
- Оновлення (#442 D6/D11): запит чекає звільнення update lease до 30 хв (`UPDATE_LEASE_WAIT_SECONDS`) зі статусом «Waiting for another update operation to finish» замість негайного FAILED.
- Модулі (#442 D17): відмова активації пояснює причину self-test.
- Watchdog (#442 D3) бере роль із `config/deployment-plan.json`; logout відкликає сесію, кожен вхід отримує унікальний токен (D8); CORE з додатковими ролями без живого локального воркера — UNHEALTHY (D13).
- Fleet показує версію, яку звітує вузол, `gpu_count` без GPU — 0 (D9); `/metrics` закрито в публічному proxy (D15); таймер оновлень — `OnCalendar` кожні 6 год (D5).
- AGENTS.md: правило коротких відповідей про виконання.
- Тести: оновлення JWT вузла, відкликання сесії, здоров'я локального воркера, очікування lease, watchdog, proxy.

## ПРАВИЛЬНА НАЗВА: 0.0.4.42
- Модулі (рішення власника 23.11.2026): нове завдання (`POST /api/jobs` і Telegram) створюється лише з READY модулями «Персонажі» та «Бренди», інакше 503 `module_is_not_active`; Telegram без них не пропонує вибору бренду чи персонажа й пояснює, який модуль вимкнено. Завдання, що вже виконуються, деактивація не зупиняє (#499).
- Ручна публікація `POST /api/jobs/{id}/publish` потребує READY модуля «Публікації».
- Сторінка «Персонажі» працює лише через API модуля Characters: перехід на старий API CORE і перемикач режимів прибрано; web-ui — 0.0.4.25.
- Тести: відмова створення завдання, ручної публікації й Telegram без модулів; `test_web_ui_container.py` запускає CORE з активними модулями.

## ПРАВИЛЬНА НАЗВА: 0.0.4.41
- CI: CORE для Browser E2E і процесний тест MPT (`test_mpt_process_lifecycle.py`) запускаються через `tests.core_app_modules_active:app`, де офіційні модулі вважаються активними; у 0.0.4.40 без контейнерів модулів API персонажів і брендів повертало 503, і `test_real_backend_character_create_reload_uniqueness_and_validation` та публікація в MPT падали.
- Тести: `test_queue_ready_inflight_have_task_fields` перевіряє контракт полів черги на власній задачі, а не на задачі щойно створеного job, яку під паралельним навантаженням встигав забрати інший код (`StopIteration`).

## ПРАВИЛЬНА НАЗВА: 0.0.4.40
- Меню панелі (рішення власника 23.11.2026): пункти сторінок модулів оголошує сам модуль у `ui.navigation` маніфесту (`label`, `group`, `admin_only`, `route`); CORE віддає їх лише для READY модулів (`GET /api/modules/navigation`). Майбутній модуль отримує пункт на свій підписаний UI автоматично; вбудовані сторінки панелі можуть задавати лише офіційні модулі, яким CORE їх відвів: characters → `/characters`, brands → `/brands`, publishing → `/published`.
- Вимкнений, несправний чи видалений модуль: пункту в меню немає (меню оновлюється без перезавантаження), guard не відкриває сторінку, а API CORE `/api/characters*`, `/api/brands*`, `/api/channels*` повертає 503 `module_is_not_active`; статичні пункти «Опубліковане», «Персонажі», «Бренди» прибрано з меню, порядок #518 збережено.
- Версії модулів: characters, brands, publishing — 0.0.4.16, web-ui — 0.0.4.24; у 0.0.4.39 `Component releases` відмовив у випуску web-ui, бо панель змінилася без підвищення версії.
- Тести: `test_queue_ready_inflight_have_task_fields` читає чергу з лімітом 500 і не залежить від кількості задач, лишених попередніми тестами; процесні й браузерні тести без контейнерів модулів вважають офіційні модулі активними (`tests/core_app_modules_active.py`, `tests/conftest.py`), нові тести меню й відмови API.

## ПРАВИЛЬНА НАЗВА: 0.0.4.39
- Issues (#521): закриває лише власник — real-tests і лабораторія після PASS або перевіреного перенесення лише пишуть підсумковий коментар і позначають Issue «готово до закриття», транспорт LAB більше не вміє закривати Issue; AGENTS.md §4.5–4.7 і документацію (контракт модулів, Monitoring, вхід у LAB, Wizard, RBAC) узгоджено з кодом.
- Модулі (#522): тести read-back після recovery — Brands (ID, канали, M:N-зв'язки після archive/restore), `shared_approvals` із репозиторію, затверджені права модуля після рестарту й відкату, повторні rollback/uninstall/restore без другого ефекту, вміст після restore (#442).
- LAB (#523, #491): окремий вузол для LAB — на ньому не розміщуються інші модулі; відмова в розміщенні й доступ LAB до бази пишуться в аудит; вхід у панель LAB акаунтом Vertep (пункт «Лабораторія» для admin, `LAB_PANEL_URL`); HTTPS-панель із обов'язковою авторизацією всіх `/api/lab/*`; налаштування LAB через `GET/PUT /api/lab/settings` і CLI `lab settings`; підписаний компонентний пакет `lab` (образи за digest), який `bootstrap-lab.sh` перевіряє й запускає без збирання.
- Видалення (#524): `vertep remove` показує короткий підсумок (CORE і модулі з версіями), пропонує бекап (повний, лише БД, без бекапу) і питає `YES/NO`; після підтвердження видаляє інсталяцію повністю (БД, дані, конфігурацію, модулі), зберігаючи сторонні й спільні ресурси; помилка бекапу блокує видалення; підтверджуються каталоги даних, а не хеші файлів, тож дані, записані службами після підтвердження, більше не блокують видалення; Backup Service отримав копію «лише БД».

## ПРАВИЛЬНА НАЗВА: 0.0.4.38
- Тести: `test_queue_ready_inflight_have_task_fields` шукає задачу створеного job і серед ready, і серед inflight та вимикає локальний fallback-виконавець; у паралельному прогоні `Component releases` 0.0.4.37 задача встигала піти з ready, і тест падав зі `StopIteration`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.37
- CI: тест probe-кліпа MPT виконується в окремому кроці job `moneyprinter-pinned-image`, лише там встановлюється системний `ffmpeg` (`VERTEP_REQUIRE_PROBE_CLIP=1`, без нього тест fail-closed); у 0.0.4.36 спільна установка `ffmpeg` переключила інші регресії MPT на реальне декодування, і вони впали на тривалості.

## ПРАВИЛЬНА НАЗВА: 0.0.4.36
- CI: у job `moneyprinter-pinned-image` встановлюється системний `ffmpeg`, який викликає обгортка MPT; регресія probe-кліпа знову проходить (у 0.0.4.35 вона впала з `FileNotFoundError: ffmpeg`).
- Publisher (#510): версію модуля піднято до `0.0.3.93`, щоб компонентний реліз опублікував підписаний маніфест із сумісністю, узятою з пакета: CORE `0.0.4.30`–`0.0.9.99`, API `publisher` 1.0 (у `publisher.0.0.3.92` ці поля були `null`).

## ПРАВИЛЬНА НАЗВА: 0.0.4.35
- Видалення Vertep (`vertep remove`): підтвердження відповіддю `YES/NO` замість введення повного SHA256 (для non-interactive залишився `--confirm <plan_sha256>`); після підтвердження команда сама зупиняє належні інсталяції тригери й виконавці оновлення, закриває приймання задач і зупиняє служби та контейнери, а не блокує видалення через активні задачі чи update/deployment; перелік ресурсів з непідтвердженою належністю блокує виконання ще до зупинки. Оновлено `docs/removal.md`.
- Backup Service (#442): відновлення прибирає каталоги, створені після знімка (наприклад, порожній `brands/<id>/` видаленого бренду), тож бренд можна створити знову; порожні каталоги самого знімка зберігаються.
- Сховище секретів: процес, що програв гонку створення ключа (`os.link`), читає ключ переможця замість його видалення, тож секрети, запечатані першим ключем, лишаються читабельними.
- Перезапуск CORE: задачі черги, на які вказував відновлений Job, одразу прибираються з черги (`restart_task_ids`, `JobStore.restart_dropped_tasks`), а не лишаються зайнятими до кінця lease.
- Лабораторія: `lab gpu release` в окремому виклику CLI повідомляє фактичне звільнення lease попереднього виклику (`released`, `lease_id`) замість `no lease to release`.
- Тести (#520): аудит актуальності всіх тестів; видалено застарілі, порожні, дублікати й тести-тавтології (близько 130), посилено слабкі перевірки, виправлено mock, що підміняли перевірювану логіку, та harness втрати Voice-воркера; CI запускає раніше пропущені тести (ffmpeg через `imageio-ffmpeg`, `moviepy==2.2.1` у MPT-job, `test_install_join_modules_e2e.py` у Browser E2E).

## ПРАВИЛЬНА НАЗВА: 0.0.4.34
- Модулі (#513): self-test відновленої версії виконується лише для модуля, що був активним або неактивним, і не повторюється після відмови в активації; відмова повертає модуль у попередній стан (`INSTALLED` або `INACTIVE`), а не `FAILED` (регресія 0.0.4.33, `test_demo_module_negative.py`).
- Модулі (#511): Update Manager застосовує перехід bundled-ролі в контейнерний пакет тієї самої версії через штатний план (крок `moves_into_container`); план завершується `DONE` лише після зміни виду модуля на `application`, відкат і відкладені вузли враховують цей перехід.

## ПРАВИЛЬНА НАЗВА: 0.0.4.33
- Модулі: воркер на CORE повідомляє вбудовані модулі не лише ролі `NODE_ROLE`, а й додаткових ролей (`NODE_ADDITIONAL_ROLES`: backup, text тощо); раніше активація такого модуля (Backup) на основному вузлі падала з «Module self-test failed», бо вузол не повідомляв модуль.
- Модулі (#513): після невдалого оновлення неактивного модуля відновлена версія теж проходить self-test; якщо перевірка не пройшла, модуль переходить у `FAILED`, а блокування записів лишається.
- Компонентні релізи (#510): маніфест компонента бере сумісність CORE/API з маніфесту пакета контейнера (`package_manifest`); для Publisher `compatibility.core` і `compatibility.api` більше не порожні.
- Модулі (#511): bundled-роль Publisher переходить у контейнерний пакет тієї самої версії через офіційне джерело — оновлення пропонується й застосовується; повторно та сама версія не пропонується.

## ПРАВИЛЬНА НАЗВА: 0.0.4.32
- Відновлення копії (#442): образ backup містить клієнт PostgreSQL 16 (версії сервера), а не новіший Debian-клієнт, що передавав `SET transaction_timeout`; перед будь-якими змінами restore звіряє версію `pg_restore` із сервером і за розбіжності відмовляє (409) без змін і без EMERGENCY; `pg_restore` виконується однією транзакцією, тож помилка не залишає базу напівочищеною.
- `/api/health` показує також глобальний стан системи (`system_state`), щоб EMERGENCY було видно поруч зі здоров'ям компонентів.
- Оновлення: «Доступна версія» не показує версію, старішу за встановлену, з перевірки до останнього встановлення.
- Центр оновлень модулів: план оновлення контейнерного модуля, не розміщеного на жодному вузлі, відхиляється одразу з причиною, а не падає на самоперевірці.

## ПРАВИЛЬНА НАЗВА: 0.0.4.31
- CORE: залежності `packaging` і `PyYAML` оголошено явно; без `packaging` в образі 0.0.4.30 не стартувала платформа модулів (сторінки «Модулі», «Оновлення модулів», heartbeat воркера повертали 500). Тест звіряє імпорти CORE з `requirements.txt`.
- Агент оновлень: новий агент із рантайму ставиться в слот перед запуском, тож перша перевірка після оновлення вже не йде старим агентом.
- Вузли: навантаження округлюється до десятих, час self-test форматований, основний вузол не можна видалити зі списку.

## ПРАВИЛЬНА НАЗВА: 0.0.4.30
- Publisher в окремому контейнері (рішення власника, #510/#511): публікацію винесено з воркера в `publishers/runner.py`; контейнер-модуль `modules/publisher/app/` лише завантажує на платформи з обліковими даними задачі, які передає воркер-власник задачі (оновлені токени повертаються в CORE); воркер передає контейнеру завантаження, коли той готовий на вузлі, інакше працює чинний шлях. Компонентний реліз `publisher.0.0.3.92` — образ `vertep-module-publisher` і підписаний пакет; перехід із ролі в контейнер через Центр оновлень, нові права погоджуються разом із планом або профілем доступу.
- Каталог модулів показує встановлений пакет оновленого офіційного модуля, а не копію з релізу; Publisher у контейнері не вимагає ролі на вузлі.
- Update Manager (#512): крок CORE виконаний лише за точної погодженої версії; інша версія або збій Update Agent зупиняють план до кроків модулів.
- Відновлення оновлення модуля (#513): блокування записів знімається лише для перевіреної відновленої версії; невдалий restore чи перевірка лишають його й позначають модуль для уваги.
- Відкат із панелі (#515): відновлена версія, що не пройшла перевірку, — це невдалий відкат із записом UPDATE «rollback to point failed», відповіддю 409 і журналом у панелі.
- CI: перелік issue реального приймання звірено з GitHub (закритий #516 прибрано).

## ПРАВИЛЬНА НАЗВА: 0.0.4.29
- Бічне меню панелі (#518): «Дашборд» першим над групою «Контент»; «Контент»: Завдання → Черга виконання → Опубліковане → Персонажі → Бренди → Шаблони обробки; «Система»: Стан системи → Алерти → Логи → Стан підключень → Вузли → Модулі → Оновлення → Бекапи → Реальні тести; вкладки налаштувань — у тому ж відносному порядку. Заголовок сторінки тепер оновлюється під час переходу з меню (раніше лишався заголовок попередньої сторінки).
- Update Manager (#512): погоджена версія плану передається агенту оновлення, і він встановлює саме цей реліз (`releases/tags/<версія>`), а не `latest`.
- Відновлення оновлення модуля (#513): після відновлення записи лишаються заблокованими до перевіреного кінцевого стану; намір і ліміт повтору зберігаються в журналі до повтору — обрив між відновленням і повтором не дає другої спроби.
- Відкат модуля з панелі (#515) виконує Update Manager як окрему операцію з власними записами журналу UPDATE; панель показує журнал відкату; блокування Update Manager спільне на всю установку.

## ПРАВИЛЬНА НАЗВА: 0.0.4.28
- Старі Docker-образи Vertep очищуються автоматично (#517): після успішного `vertep apply-update` і bootstrap `scripts/prune-images.py` записує версію та її образи (`config/installed-versions.json`) і видаляє лише образи Vertep поза трьома останніми успішними версіями, не використані жодним контейнером; `<none>` — лише з міткою джерела Vertep; `dangling=true` не використовується (containerd). Після невдалого оновлення очищення не запускається.

## ПРАВИЛЬНА НАЗВА: 0.0.4.27
- Реліз не перезбирає образ, якщо його Dockerfile і скопійовані файли не змінилися з попереднього релізу (мітка `org.vertep.inputs`, `scripts/image-reuse.py`) і образ не старший за 7 днів (`IMAGE_REUSE_MAX_AGE_DAYS`): ставить тег нової версії на той самий digest. Core, web-ui і moneyprinter, що вшивають версію, збираються завжди. Цей реліз збирає все один раз, щоб образи отримали мітку.
- Центр оновлень модулів: офіційні модулі з власним контейнером, встановлені з релізом Vertep, отримують джерело `github:fylypovych/vertep` і оновлюються підписаним пакетом окремо від CORE.
- Публікація модулів: план завжди містить тег релізу — пакет дозбирується в наявний реліз `<модуль>.<версія>`, а не в «порожній» (run 44890975001).

## ПРАВИЛЬНА НАЗВА: 0.0.4.26
- CI: кваліфікація Ubuntu bootstrap бере для перевірки rollback лише релізи Vertep (`A.B.C.D`), а не релізи модулів (`web-ui.0.0.4.20` став першим у списку й зламав CI 0.0.4.25). Включає виправлення локального воркера з 0.0.4.25.

## ПРАВИЛЬНА НАЗВА: 0.0.4.25
- Локальний воркер CORE-сервера ходить до proxy всередині мережі Docker (`https://proxy:8443`) і довіряє лише закріпленому сертифікату CORE: на стенді з 0.0.4.23 публічна адреса з `WEB_DOMAIN` була недоступна з контейнера, і воркер перезапускався з «Connection refused». Пропозиція реєстрації з 0.0.4.23 замінюється одразу.

## ПРАВИЛЬНА НАЗВА: 0.0.4.24
- Публікація релізів модулів: Web UI піднято до 0.0.4.20 (його файли — весь `web-v2`); відмова одного компонента більше не зупиняє публікацію інших (job падає наприкінці, щоб відмову було видно); модуль, файли якого не змінилися з його релізу, не вважається помилкою й не перевидається; пакети дозбираються лише для модулів із власним образом. Звідси реліз `monitoring.0.0.4.16` і пакети в релізах 0.0.4.15.

## ПРАВИЛЬНА НАЗВА: 0.0.4.23
- Локальний воркер CORE-сервера реєструється як вузол із mTLS-сертифікатом і ходить до CORE через proxy: раніше кожен його heartbeat отримував 401, тож на установці з одним сервером не було вузлів, модулі не активувались, а завдання стояли в черзі (рішення власника 20.11.2026).
- Агент оновлення в A/B-слоті (#514) читає версію й `.env` установки, а не слота: перевірка оновлень більше не падає з «Current version is older than the supported upgrade path».
- Telegram: id чату й повідомлення передаються в PostgreSQL як текст — створення завдання з бота більше не падає з «operator does not exist: text = bigint».
- Повноцінні релізи модулів: образ модуля і підписаний Ed25519 `package.json` (маніфест з образом за digest, міграції, UI) у релізі `<модуль>.<версія>`; релізи 0.0.4.15 дозбираються пакетами; ключ видавця `vertep` у `config/module-trust/publishers.json`.
- Monitoring 0.0.4.16: сторінка модуля без CDN — Chart.js 4.5.1 і стилі вбудовано, працює в ізольованому iframe.
- Модулі: Web UI — системний компонент (стан контейнера, без дій установки); помилка дії показується в картці модуля; права офіційного модуля можна погодити до встановлення; FAILED-розгортання попередньої версії та його алерт більше не висять після оновлення.
- Резервні копії: адміністратор може повторно завантажити ключ шифрування з підтвердженням паролем, записом у журнал SECURITY та алертом.
- Реальні тести: S02, S07, S08 прибрано (їхні issue закриті); S03 на стенді без GPU — «Не застосовно»; «Не переведено» → «Ручна процедура (не автоматизовано)»; перелік issue звірено з GitHub (#441, #442, #516), CI перевіряє розбіжність.
- Оновлення: банер підготовки показується лише коли є оновлення; завдання без workflow підказує, що використано демо-workflow.

## ПРАВИЛЬНА НАЗВА: 0.0.4.22
- Перша публікація окремих релізів модулів (#510): workflow «Component releases» задає ідентичність `vertep-release[bot]` перед створенням анотованих тегів `<модуль>.<версія>`; публікацію ввімкнено змінною `COMPONENT_RELEASES_ENABLED`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.21
- Панель оновлень модулів (#515) читає дані фоновими запитами: відповідь 401/403 на її запити більше не переводить користувача з розділу «Оновлення» на сторінку входу, помилка показується в самій панелі (Browser E2E Центру оновлень).

## ПРАВИЛЬНА НАЗВА: 0.0.4.20
- Компонентні версії (#510): реєстр компонентів, версії `A.B.C.D` з переносом після 99, теги `<component>.<version>`, підписаний маніфест компонентного релізу, вибір тестів за впливом зміни, workflow компонентних релізів (публікація вмикається змінною `COMPONENT_RELEASES_ENABLED`; компонентний реліз ніколи не стає latest). Модулі отримали перші незалежні номери за історією (звірено з таблицею #509; відповідність «спільний реліз → версія → digest» — `config/component-transition.json`). AGENTS.md §2.20.
- Джерела модулів (#511): встановлення з Module Registry або GitHub URL, оновлення лише із закріпленого джерела, перевірки стабільності, підпису, хешу, сумісності, залежностей і вразливостей, профілі доступу minimal/standard/elevated, кеш пакетів на CORE, підписаний фід вразливостей і автоматичне блокування за підтвердженою критичною загрозою.
- Update Manager (#512): план із версіями, етапами за залежностями й вузлами, погодження перед виконанням, паралельні незалежні модулі й послідовні вузли, перевірки контейнера/API/БД/залежностей до READY, відкладені вузли з повторною перевіркою після reconnect, спільний план CORE + модуль, відновлення сумісного набору.
- Відновлення оновлень (#513): блокування записів після drain, перевірені snapshots, повторна доставка без подвійного застосування, рівно один автоматичний повтор і зупинка з тривогою адміністратору, точки ручного rollback з підтвердженням втрати пізніших записів, зберігання активної та двох попередніх версій, окреме повне очищення архівів.
- A/B Update Agent (#514): два перевірені локальні слоти агента; перемикання лише після локальної перевірки готовності, Watchdog повертає попередній слот, недоступний CORE не відкидає робочий слот.
- Панель Updates (#515): рекомендації з оцінкою ризику, план/погодження/запуск через Update Manager, прогрес, точки rollback, категорія UPDATE у журналі з прив'язкою до операції.
- Інструкції для тестових агентів реальних перевірок: `AGENTS-GPU.md`, `AGENTS-NOGPU.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.4.19
- Browser E2E: смоук-сесія мокає також «Спільний контент» сторінки «Бренди» (#500). Без цього справжній CORE відповідав 401 на запит `/api/shared-content`, панель переходила на вхід, а звідти — на дашборд, і тест «Бренди» нестабільно падав.

## ПРАВИЛЬНА НАЗВА: 0.0.4.18
- Модулі працюють у типовому статичному режимі workflow: реєстр, lifecycle, каталог «Модулі», «Вузли», Gateway модулів, Brands і звіти Worker про модулі використовують окремий модульний runtime, незалежний від динамічних шаблонів workflow. Раніше на стандартній установці сторінка «Модулі» показувала «Шаблони workflow не налаштовано». Задачі модулів на спільних можливостях Worker у статичному режимі отримують зрозумілу відмову 409.
- Служба розгортання на хості (`vertep-deployment.service`) більше не падає: runtime bundle містить модуль `adapters/comfyui_runtime.py`, який імпортує `apply-deployment.py`. Новий тест збирає підписаний bundle і запускає всі хост-скрипти системним Python без репозиторію.
- Сторінка «Модулі» має власний заголовок.

## ПРАВИЛЬНА НАЗВА: 0.0.4.17
- Виправлено тест перевірки відновлення MoneyPrinter: він назавжди вимикав `time.sleep` для всього процесу pytest, через що наступні процесні тести (контур Web UI #504, Redis, provider) не дочікувалися старту своїх процесів у послідовному прогоні release workflow. Тепер заміна діє лише в межах тесту.
- Контейнерний тест панелі (#504) чекає CORE і proxy за дедлайном; тимчасову діагностику прибрано.

## ПРАВИЛЬНА НАЗВА: 0.0.4.16
- Контейнерний тест панелі (#504) запускає CORE з чистим ізольованим оточенням (окремі каталоги стану, HOME, вивід без буферизації); при збої старту тест показує стан процесу, ліміти, планувальник і стек потоків.
- Тест збору Monitoring (#503) перевіряє історію тривоги в порядку вставки записів, а не за часовими мітками, що можуть збігатися.

## ПРАВИЛЬНА НАЗВА: 0.0.4.15
- Контейнерний тест панелі (#504) чекає, доки proxy через ретранслятор дістанеться до справжнього CORE, і лише тоді перевіряє маршрути (усунуто гонку з відповіддю 502 у CI).

## ПРАВИЛЬНА НАЗВА: 0.0.4.14
- Інтерфейси модулів (Characters, Brands, Publishing, Monitoring, Storyboard) отримують дані через панель: розширення без власної мережі надсилає запит `postMessage`, панель виконує його лише в межах API цього модуля з сесією користувача; права й аудит, як і раніше, вирішують Gateway і CORE. Раніше інтерфейси модулів у панелі не могли завантажити дані.
- Storyboard (#501): браузерний сценарій правки на сторінці завдання з читанням нової версії в модулі; read-back версій, сцен, правки, погодження й хешів зображень після відновлення справжнім Backup Service.
- Web UI (#504): контейнерний тест оновлення й відкату панелі працює зі справжнім процесом CORE, реальною сесією та задачею Worker, узятою до відкату й завершеною після нього.
- Тест життєвого циклу MoneyPrinter налаштовує канал публікації через admin API відповідно до правила облікових даних каналу (#502).

## ПРАВИЛЬНА НАЗВА: 0.0.4.13
- Публікація (#502, рішення власника): модуль Publishing лише показує публікації й передає дії редактора до CORE разом із підписаним Gateway короткоживучим контекстом користувача; CORE сам перевіряє права на бренд і канал та пише в аудит реального користувача. Власна БД і логіка відправлення прототипу прибрані — відправляє Worker.
- Канали (#502): один набір облікових даних на канал, Worker отримує лише секрет каналу свого завдання. Новий канал без секрету блокує публікацію з чіткою помилкою; глобальні облікові дані платформи — лише за явним дозволом адміністратора (з аудитом і попередженням). Панель «Облікові дані» в каналах бренду.
- Автоматична публікація після погодження — за політикою каналу (бренд або перевизначення каналу) з дотриманням погоджень спільного контенту.
- Storyboard (#501): модуль без власної БД — читає сторіборди з job через API CORE; версії, ревізії й погодження лишаються в job.
- LAB (#493): спільна identity адміністратора — CORE видає короткоживуче підписане Ed25519 твердження, LAB його перевіряє.
- Monitoring (#503): модуль розміщується на будь-якому сумісному вузлі; збирає метрики, стан перевірок і тривоги з CORE (`monitoring.read`) з історією спрацювання→підтвердження→відновлення; виправлено маршрути окремої тривоги, читання JSONB і статистику. CORE працює без модуля.
- Модулі: відновлення архіву замінює рядки, засіяні міграцією, замість дублювання (раніше блокувало видалення модулів із типовими налаштуваннями).
- Web UI (#504): панель кожні 30 с повторно перевіряє CORE — відновлює з'єднання без перезавантаження й попереджає про несумісний API після оновлення CORE; показує SHA своєї збірки.

## ПРАВИЛЬНА НАЗВА: 0.0.4.12
- Роль viewer видалено повністю: лишилися admin і moderator; невідома збережена роль діє як модератор без брендів. UI отримує бренди модератора із сесії; модератор без брендів не створює job. Browser E2E використовує акаунт модератора.
- Бренди (#500, рішення власника): модуль Brands став єдиним власником брендів, каналів (канал↔бренди M:N без копій підключення) і політик публікації (бренд і перевизначення каналу). CORE працює з ними через модуль (`core/brand_store.py`) і не повертається тихо до старих даних; `POST /api/brands/migrate-to-module` переносить наявні бренди й канали зі збереженням ID. Модератор змінює лише свої бренди.
- «Спільний контент» (#500): погодження всіх брендів-власників персонажів; зміна персонажа в job перевіряється модулем і додає власника; бренд-власник створює власну незалежну публікацію того самого артефакту зі своїми текстами; revoke і зміна джерела зупиняють ще не розпочаті відправлення; перевірено конкурентний revoke/старт відправлення.
- Characters (#499): наскрізний тест на тимчасовому PostgreSQL — встановлення й активація пакета з власною schema, API і UI, міграція legacy-персонажів з явним власником, деактивація при запущеному й погоджуваному матеріалі, архів і відновлення з read-back ID, власників, референсів та історії.
- Встановлення (#496): Browser-тест першого встановлення з вибором модуля у Wizard, токена приєднання у «Вузлах», enrollment з повтором, розміщення й активації модуля у «Модулях» та заборони для модератора.
- LAB (#493 AC6): кожен виклик LAB до CORE (`/lab-lease/v1/…`), включно з probes і відмовами, записується в audit trail платформи.
- Bootstrap (#507): адреса UI перевіряється суворо — `PUBLIC_URL` з неіснуючим IP, query/fragment, обліковими даними чи недопустимим портом ігнорується, некоректні IPv6/IPv4 кандидати не друкуються; шлях Wizard (`/setup?token=…`) складається коректно й для `PUBLIC_URL` з підшляхом.
- Web UI (#504): відкат панелі на попередній образ зберігає активну сесію (cookie належить CORE), CORE і його фонова робота не перезапускаються; панель показує свою збірку після оновлення та відкату (стан версії в сайдбарі — signals). Додано контейнерний тест оновлення→відкату з перевіркою digest образу та некешованого shell.

## ПРАВИЛЬНА НАЗВА: 0.0.4.11
- Ролі доступу: admin і moderator (рішення власника); роль viewer прибрано, збережений viewer стає модератором без брендів. Модератор створює job, погоджує й публікує матеріали лише своїх брендів; сесія повідомляє його бренди, UI враховує бренд job.
- Налаштування → «Користувачі»: admin створює модераторів, призначає бренди, змінює роль і пароль, видаляє облікові записи (`/api/settings/users`).
- Brands → «Спільний контент» (#500): job із персонажем іншого бренду фіксує бренд-власника; публікація потребує його погодження активної версії (version + sha256), pending не публікує, revoke і зміна файлу зупиняють ще не розпочаті відправлення; рішення зберігаються з історією.
- Characters (#499): CORE перед новим job перевіряє персонажа через модуль (власник завжди, інший бренд — лише активний), недоступний модуль не пропускає job; бренд передається явно, користувач брендом не вважається; модератор змінює персонажів своїх брендів.
- Модулі (#493/#494): schema/role PostgreSQL прив'язано до module ID, колізії `a-b`/`a_b` і довгих ID відхиляються, чужі дані не перевикористовуються й не видаляються; тимчасова схема перевірки архіву поза простором `mod_`; після uninstall і відкликання вузла застарілі екземпляри втрачають READY/API/UI/dispatch.
- Monitoring (#503): історія у власній schema модуля, типово 3 дні з автоматичною ротацією, admin збільшує строк у панелі модуля; manifest і міграції узгоджено з контрактом модулів.
- Web UI (#504): панель винесено в окремий контейнер `web-ui` за proxy (`/api` → CORE, решта → панель); CORE-образ панелі більше не містить; панель показує свою збірку й попереджає про несумісний API CORE.
- Release: образи модулів (Characters, Monitoring, Brands, Storyboard, Publishing) збираються перед CORE і вшиваються в нього за sha256; CORE-образ тепер містить каталог `modules/`. Виправлено неіснуючу версію pg8000 і користувача 65532 в образах модулів.
- Bootstrap (#507): після встановлення й оновлення показується налаштований `PUBLIC_URL`/`WEB_DOMAIN`, а без нього — усі адреси хоста замість першої довільної.
- Додано наскрізний тест встановлення CORE, приєднання вузла з повтором, вибору модуля й вузла та відкликання (#496); відкликаний вузол одразу втрачає модулі.

## ПРАВИЛЬНА НАЗВА: 0.0.4.10
- Під час відкату конфігурації провайдера CORE очікує підтвердження від Worker, якщо останній звіт для відновленої ревізії ще містить помилку. Додано регресійний тест.
- Для встановлення медіазалежностей у CI використано офіційне дзеркало Ubuntu через HTTPS замість дзеркала Azure.

## ПРАВИЛЬНА НАЗВА: 0.0.4.9
- Виправлено браузерний smoke-тест навігації: додано тестові відповіді для API модуля Characters і розширень інтерфейсу.
- Для тимчасового PostgreSQL, який створюють інтеграційні тести через initdb, явно задано кодування UTF-8.

## ПРАВИЛЬНА НАЗВА: 0.0.4.8
- Вилучено legacy-інсталятор install.sh, його активні згадки та тести. Штатне встановлення виконує bootstrap.sh.
- Відокремлено тестові залежності від runtime. CI, Browser E2E і release prepare отримують pytest та залежності Characters, зокрема pg8000.
- Дозволено фінальний FFmpeg-монтаж на CPU Text Worker. Узгоджено capabilities, self-test FFmpeg, Compose і відновлення задачі після втрати Worker.
- Оновлено документацію й процесні та Browser перевірки для CPU-монтажу, реєстрації вузлів і розміщення модулів.

## ПРАВИЛЬНА НАЗВА: 0.0.4.7
- Додано залежності модуля Characters до тестового оточення, щоб інтеграційні тести знаходили pg8000.
- У media-acceptance встановлюються лише відсутні Redis та eSpeak NG. Перевіряється FFmpeg, який використовує адаптер, зокрема з пакета imageio-ffmpeg за відсутності системного бінарника.

## ПРАВИЛЬНА НАЗВА: 0.0.4.6
- Відновлено роботу сторінки «Персонажі» через наявний API CORE, коли модуль Characters недоступний або реєстр модулів не налаштовано.
- Уточнено маршрути, перевірку готовності профілів і перенесення даних Characters зі збереженням наявних файлів та референсів.
- Оновлено Dockerfile і залежність pg8000 для окремого контейнера Characters.
- Оновлено перевірки Characters та Browser E2E для сторінки «Модулі» і роботи з персонажами.

## ПРАВИЛЬНА НАЗВА: 0.0.4.5
- Виправлено визначення відеодвижка в snapshot фінального монтажу та відмову для стороннього движка без ID.
- Відновлено читання залежностей `requires` із маніфестів модулів і підтримку вкладених маніфестів у бекапі workflow.
- Оновлено перевірки фінального монтажу, повторних спроб і відновлення під виконання на Worker, зокрема процесні перевірки Native, Voice і Publisher та звіт приймання MoneyPrinter.
- Узгоджено Browser E2E з API Characters і сторінкою «Модулі», додано англійські переклади інтерфейсу персонажів.

## ПРАВИЛЬНА НАЗВА: 0.0.4.4
- Виправлено генерацію ID персонажа: формат character_<hex> для узгодження з E2E.

## ПРАВИЛЬНА НАЗВА: 0.0.4.3
- Виправлено тест sidebar-groups: очікування пункту меню «Ролі» змінено на «Модулі».

## ПРАВИЛЬНА НАЗВА: 0.0.4.2
- Виправлено тимчасове ім’я Worker assembly output: розширення контейнера лишається останнім для визначення формату FFmpeg.
- Замінено фіктивний assembly artifact у тестах API на authenticated Worker claim, виконання чинного executor та надсилання результату.
- Оновлено generation gate і документацію: фінальний native FFmpeg-монтаж виконується Worker, виняток render у CORE прибрано.

## ПРАВИЛЬНА НАЗВА: 0.0.4.1
- Узгоджено VERSION і релізну документацію після виправлення назви попереднього commit на 0.0.4.0; продовжено нумерацію з переносом розряду.
- Виправлено Angular build: тип запиту збереження персонажа відокремлено від відповіді модуля, явно типізовано відповіді DELETE в ResourcesApiService.
- Узгоджено UI співпраці персонажа з backend: список brand IDs, додавання та видалення за brand ID, без неіснуючих полів permission_level/id/active для співпраці.

## ПРАВИЛЬНА НАЗВА: 0.0.4.0
- Додано owner_brand_id та active до типів персонажа, метод читання співпраці й обов'язкові поля payload; виклики додавання та видалення співпраці прив'язано до brand ID.

## ПРАВИЛЬНА НАЗВА: 0.0.3.99
- Виправлено тести CI (`test_health_and_job_flow`, `test_regenerate_preserves_inputs_and_replaces_generated_artifacts`, `test_job_export_import_and_optimistic_lock`, `test_distributed_worker_result`): додано helper `_complete_assembly_task()` для завершення assembly задач; оновлено тести для очікування статусу ASSEMBLY та завершення assembly перед перехідом до VIDEO_PENDING_APPROVAL; `test_distributed_worker_result` реєструє GPU worker з capability `video_assembly`.
- Виправлено тест API routes snapshot (`test_all_method_path_contracts_match_the_before_extraction_snapshot`): додано відсутній маршрут `GET /api/nodes/module-catalog` до списку execution.
- Assembly pipeline (#498): всі тести тепер правильно перевіряють job flow через ASSEMBLY статус (Worker з video_assembly capability виконує фінальний монтаж).

## ПРАВИЛЬНА НАЗВА: 0.0.3.98
- Виправлено `bundled_manifest()` у `core/module/lifecycle.py` для підтримки обох форматів manifest.yaml (flat та nested `module:`).
- Оновлено `ModuleManifest.from_dict()` у `core/module/manifest.py` для автоматичного мапінгу nested формат полів (`runtime`, `database`, `health_check`, `namespace`, `provides_capabilities`, `requires_capabilities`) в очікувану flat структуру.
- Виправлено тести модулів (`test_brands_module.py`, `test_monitoring_module.py`, `test_publishing_module.py`, `test_storyboard_module.py`, `test_web_ui_module.py`): використовують `ModuleManifest.from_dict(bundled_manifest(...))` та доступ до атрибутів безпосередньо.
- Тести модулів проходять: 31 passed, 5 skipped (async lifecycle tests потребують pytest-asyncio).

## ПРАВИЛЬНА НАЗВА: 0.0.3.97
- Web UI Application Module (#504): повний модуль `modules/web-ui/` (manifest schema 2.0, application, namespace `web-ui`, UI entry `index.html`); залежності від усіх модулів (`characters`, `brands`, `storyboard`, `publishing`, `monitoring`); уніфікований веб-інтерфейс з боковим меню навігації, дашбордом статистики, інтеграцією всіх модулів через iframe, управління темами, конфігурацією та навігацією.
- Web UI: API для конфігурації (`/api/modules/web-ui/v1/config`), тем (`/themes`), навігації (`/navigation`), інформації про модулі (`/modules`); таблиці: `ui_config`, `ui_themes`, `ui_navigation`; capabilities: web_ui.
- CORE інтеграція: `"web-ui"` у `BUNDLED` lifecycle та `BUNDLED_LABELS` каталогу; тест `tests/test_web_ui_module.py` (каталог, install/lifecycle, сумісність, залежності, capabilities).
- Web UI: оновлено `ResourcesApiService` з методами модуля (`moduleUIConfigs`, `moduleSetUIConfig`, `moduleUIThemes`, `moduleDefaultUITheme`, `moduleCreateUITheme`, `moduleUpdateUITheme`, `moduleDeleteUITheme`, `moduleUINavigation`, `moduleCreateUINavigation`, `moduleUpdateUINavigation`, `moduleDeleteUINavigation`, `moduleModuleInfo`, `moduleMigrateWebUI`).
- Головний UI: `index.html` з адаптивним сайдбаром, дашбордом (вузли, алерти, персонажі, публікації), швидкими діями, вкладками для кожного модуля, модальним вікном тем.

## ПРАВИЛЬНА НАЗВА: 0.0.3.96
- Monitoring Application Module (#503): повний модуль `modules/monitoring/` (manifest schema 2.0, application, namespace `monitoring`, UI entry `index.html`); метрики (name, value, labels, node_id), алерти (info/warning/critical, fire/resolve), health checks (healthy/degraded/unhealthy), системні логи (debug/info/warning/error/critical), агрегована статистика системи, очищення старих даних.
- Monitoring: CRUD API (`/api/modules/monitoring/v1/metrics`, `/alerts`, `/health`, `/logs`, `/stats`), fire/resolve алерти, історія health checks, очистка; таблиці: `metrics`, `alerts`, `health_checks`, `system_logs`; capabilities: monitoring, metrics, alerting.
- CORE інтеграція: `"monitoring"` у `BUNDLED` lifecycle та `BUNDLED_LABELS` каталогу; тест `tests/test_monitoring_module.py` (каталог, install/lifecycle, сумісність, capabilities).
- Web UI: оновлено `ResourcesApiService` з методами модуля (`moduleMetrics`, `moduleLatestMetrics`, `moduleRecordMetric`, `moduleAlerts`, `moduleCreateAlert`, `moduleUpdateAlert`, `moduleFireAlert`, `moduleResolveAlert`, `moduleHealth`, `moduleHealthHistory`, `moduleRecordHealth`, `moduleLogs`, `moduleAddLog`, `moduleStats`, `moduleCleanup`, `moduleMigrateMonitoring`).

## ПРАВИЛЬНА НАЗВА: 0.0.3.95
- Publishing Application Module (#502): повний модуль `modules/publishing/` (manifest schema 2.0, application, namespace `publishing`, UI entry `index.html`); залежності від `storyboard` і `brands`; адаптери для YouTube, TikTok, Facebook, Instagram, Threads, Telegram; канали публікації з обліковими даними, публікації з плануванням/статусами/результатами по платформах; власницька модель, співпраця (read/write/admin) на рівні каналу/публікації, міграція legacy даних.
- Publishing: CRUD API (`/api/modules/publishing/v1/channels`, `/publications`), публікація на платформах (`/publish`), співпраця, міграція; таблиці: `publishing_channels`, `publications`, `publishing_collaborations`, `publishing_audit`; 6 адаптерів платформ.
- CORE інтеграція: `"publishing"` у `BUNDLED` lifecycle та `BUNDLED_LABELS` каталогу; тест `tests/test_publishing_module.py` (каталог, install/lifecycle, сумісність, залежності, capabilities).
- Web UI: оновлено `ResourcesApiService` з методами модуля (`modulePublishingChannels`, `moduleCreatePublishingChannel`, `moduleUpdatePublishingChannel`, `moduleDeletePublishingChannel`, `modulePublications`, `moduleCreatePublication`, `moduleUpdatePublication`, `moduleDeletePublication`, `modulePublishPublication`, `modulePublishingChannelCollaborations`, `modulePublicationCollaborations`, `moduleMigratePublishingChannels`).

## ПРАВИЛЬНА НАЗВА: 0.0.3.94
- Storyboard Application Module (#501): повний модуль `modules/storyboard/` (manifest schema 2.0, application, namespace `storyboard`, UI entry `index.html`); залежності від `characters` і `brands`; сценарії (acts, scenes, characters), сцени, сторіборди (панелі з timing/image_ref); власницька модель, співпраця (read/write/admin) на рівні скрипта/сцени/сторіборду, активація/деактивація, міграція legacy даних.
- Storyboard: CRUD API (`/api/modules/storyboard/v1/scripts`, `/scenes`, `/storyboards`), співпраця, активація/деактивація, міграція; таблиці: `scripts`, `scenes`, `storyboards`, `storyboard_collaborations`, `storyboard_audit`.
- CORE інтеграція: `"storyboard"` у `BUNDLED` lifecycle та `BUNDLED_LABELS` каталогу; тест `tests/test_storyboard_module.py` (каталог, install/lifecycle, сумісність, залежності).
- Web UI: оновлено `ResourcesApiService` з методами модуля (`moduleScripts`, `moduleCreateScript`, `moduleUpdateScript`, `moduleDeleteScript`, `moduleActivateScript`, `moduleDeactivateScript`, `moduleScriptScenes`, `moduleScriptCollaborations`, `moduleScenes`, `moduleCreateScene`, `moduleUpdateScene`, `moduleDeleteScene`, `moduleStoryboards`, `moduleCreateStoryboard`, `moduleUpdateStoryboard`, `moduleDeleteStoryboard`, `moduleStoryboardCollaborations`, `moduleMigrateScripts`).

## ПРАВИЛЬНА НАЗВА: 0.0.3.93
- Brands Application Module (#500): повний модуль `modules/brands/` (manifest schema 2.0, application, namespace `brands`, UI entry `index.html`); власницька модель (один user-власник), співпраця без співвласності (read/write/admin), активація/деактивація блокує нові співпраці, міграція legacy даних.
- Brands: CRUD API (`/api/modules/brands/v1/brands`), співпраця, активація/деактивація, міграція legacy даних; таблиці: `brands`, `brand_collaborations`, `brand_audit`.
- CORE інтеграція: `"brands"` у `BUNDLED` lifecycle та `BUNDLED_LABELS` каталогу; тест `tests/test_brands_module.py` (каталог, install/lifecycle, сумісність).
- Web UI: оновлено `ResourcesApiService` з методами модуля (`moduleBrands`, `moduleCreateBrand`, `moduleUpdateBrand`, `moduleDeleteBrand`, `moduleActivateBrand`, `moduleDeactivateBrand`, `moduleBrandCollaborations`, `moduleAddBrandCollaboration`, `moduleRemoveBrandCollaboration`, `moduleMigrateBrands`).

## ПРАВИЛЬНА НАЗВА: 0.0.3.92
- Characters Application Module (#499): повний модуль `modules/characters/` (manifest schema 2.0, application, namespace `characters`, UI entry `index.html`); власницька модель (один бренд-власник), співпраця без співвласності (read/write/admin), активація/деактивація блокує нові співпраці, перевірка повноти профілю блокує генерацію, міграція зберігає ID/історію/посилання.
- Characters: CRUD API (`/api/modules/characters/v1/characters`), референси, співпраця, активація/деактивація, міграція legacy даних (`migrate_existing_characters`); таблиці: `characters`, `character_profiles`, `character_references`, `character_collaborations`, `character_audit`.
- CORE інтеграція: `"characters"` у `BUNDLED` lifecycle та `BUNDLED_LABELS` каталогу; тест `tests/test_characters_module.py` (каталог, install/lifecycle, сумісність).
- Web UI: оновлено `ResourcesApiService` з методами модуля (`moduleCharacters`, `moduleCreateCharacter`, `moduleUpdateCharacter`, `moduleDeleteCharacter`, `moduleCharacterReferences`, `moduleUploadCharacterReference`, `moduleDeleteCharacterReference`, `moduleCharacterCollaborations`, `moduleAddCharacterCollaboration`, `moduleRemoveCharacterCollaboration`, `moduleActivateCharacter`, `moduleDeactivateCharacter`, `moduleMigrateCharacters`).
- Web UI: `CharactersComponent` мігрує на module API, UI для власник бренд, активний статус, активація/деактивація, керування співпрацею, кнопка міграції (admin).

## ПРАВИЛЬНА НАЗВА: 0.0.3.91
- Модулі (#496): адміністраторська каталог модулів і вузлів (`/api/nodes/module-catalog`) — одна користувацька вибірка «модуль + вузол» замість внутрішніх ролей/Worker/capabilities; вузол, що не може запустити модуль (GPU, пам'ять, профіль LAB, відсутне runtime), показує чесну причину і відмовляє в розміщенні; нічого не показується READY без звіту Worker і lifecycle модуля.
- Модулі (#496): валідація placement з причиною (`core/module/catalog.py::check_placement`), новий метод `ModuleInstanceRegistry.installed_manifest()`.
- Модулі (#498): весь фінальний монтаж (включно з нативним FFmpeg) виконується Worker-ом; CORE лише формує незмінну спробу (snapshot engine/config/input, submit key), ставить в чергу і пізніше верифікує/імпортує результат; немає CORE-side render і fallback — відсутній/нездатний Worker залишає задачу в черзі (відмова, не підміна).
- Web UI: новий розділ «Модулі» (`/modules`) з `ModuleManagementComponent`, API сервіси `ModuleManagementApiService` (catalog, lifecycle, placement, approval) і `CoreRuntimeApiService` (runtime state); бічна панель — «Розширення модулів» замість «Ролі», налаштування — видалено `RolesSectionComponent`; мастер першого запуску — «Встановлення: CORE або вузол» з вибором модулів замість ролей вузла.
- Тести: `tests/test_module_catalog.py` (i.0.0.4.96 AC2/AC4/AC5), оновлено `test_bootstrap_wizard.py`, `test_demo_module_e2e.py`, `test_module_trust_isolation.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.90
- Модулі (#495): демонстраційний application-модуль `examples/modules/demo-notes` (API, UI, власна таблиця, фонова служба, виклик спільної `text_generation` через CORE) і скрипт збирання/підпису; Worker-супервізор `worker/application_supervisor.py` запускає контейнери розміщених модулів (`VERTEP_APPLICATION_MODULES=true`).
- Модулі (#495): API для модулів — задачі на задекларованих спільних capabilities (`/api/modules/self/tasks`), адреса власної БД, призначення модулів вузлу (`/api/modules/node-assignments`).
- Модулі (#497): Text, Image/Video, Voice, Publisher і Backup керуються як bundled-модулі через спільні lifecycle/placement; перемикання маршруту при claim (`core/module/routing.py`), legacy-шлях ролі збережено до перевіреного retirement; нові модулі `publisher` і `backup` над чинними виконавцями.
- Модулі: виправлено блокування event loop CORE під час self-test lifecycle, видачу токена до першого звіту вузла, placement до першого звіту та відновлення версії під час rollback.
- Тести CI: модульна БД працює з PostgreSQL у кодуванні SQL_ASCII (`client_encoding=UTF8`), ролі модулів унікальні для кожної бази кластера; демо-e2e пропускається з поясненням, якщо контейнери не досягають loopback CORE.
- Тести: `tests/test_demo_module_e2e.py`, `tests/test_demo_module_negative.py`, `tests/test_role_module_migration.py`, `tests/test_role_module_routing.py`; документація — `docs/architecture/contracts/module_contract.md` §17–19, AGENTS.md §14.

## ПРАВИЛЬНА НАЗВА: 0.0.3.89
- Модулі (#492): розділено вузол, визначення модуля та екземпляр модуля на вузлі (`core/module/instances.py`); кілька вузлів із тим самим модулем більше не затирають один одного.
- Модулі (#492): manifest схеми 2.x з negotiation і читанням legacy 1.x; адміністраторський placement, LAB-placement лише на nonproduction VM, dispatch лише на READY розміщені екземпляри з фіксацією версії вибраного вузла.
- Модулі (#493): довіра видавцю/provenance (`publishers.json`), fork без успадкування довіри, підписані digest UI; погодження permissions адміністратором і повторне погодження при розширенні.
- Модулі (#493): application-код лише в обмеженому контейнері (`worker/application_container.py`), API gateway `/api/modules/{namespace}/v{major}/...`, scoped secrets модулів, ізольовані UI extensions у sandbox iframe Web UI, повний audit trail модулів.
- Модулі (#494): транзакційний lifecycle install/activate/deactivate/update/rollback/uninstall з журналом і відновленням після перезапуску; власна схема й роль PostgreSQL з migrations; перевірений незашифрований архів перед видаленням (лише адміністратор).
- Тести: `tests/test_module_contract.py`, `tests/test_module_trust_isolation.py`, `tests/test_module_ui_browser_e2e.py`, `tests/test_module_lifecycle.py` (реальні PostgreSQL, Docker, Chromium); документація — `docs/architecture/contracts/module_contract.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.88
- README: актуалізовано встановлення Ubuntu 24.04/26.04, дві Telegram-інтеграції, поточні можливості LAB та команди `пуш` / `тест` / `реліз`.
- README: погоджену модель VERTEP → ВУЗОЛ → МОДУЛЬ, вимоги #487/#491 та перенесення FFmpeg на Worker відокремлено від уже реалізованих можливостей; додано посилання на агрегатор і GPU/NOGPU приймання.
- AGENTS.md §4.2: закріплено GPU/NOGPU після числового ідентифікатора ir, правила поділу змішаних критеріїв і закриття перевірено перенесених джерел як not_planned.
- Змінено лише документацію та супровідні файли версії; реалізацію модульної архітектури й реальне приймання цим оновленням не оголошено виконаними.

## ПРАВИЛЬНА НАЗВА: 0.0.3.87
- Панель LAB: колонка «Час» в «Історії» показує `timestamp` записів audit trail; раніше вона читала неіснуюче поле `at` і була порожньою.
- Панель LAB: у «Пакетній перевірці ir» поле доказу спочатку порожнє, шаблон — лише підказка; порожнє поле дає зрозумілу помилку. Раніше поле містило JSON, схожий на готовий доказ (`0.0.0.0`, `0000000`, «усі критерії виконані»).
- `bootstrap-lab.sh`: фінальне повідомлення підставляє реальних користувача, IP VM і `LAB_WEB_PORT` у команду SSH-тунелю та адресу панелі. Тест: `tests/test_lab_supported_os.py`.
- Аудит `audit/audit-1511.md`: огляд панелі LAB (Г5–Г8), створення #491 (var.0.0.4.91), звірка #469 і його перенесення в #491.

## ПРАВИЛЬНА НАЗВА: 0.0.3.86
- LAB: виправлено `lab-web`, що перезапускався по колу з `open() "/etc/nginx/nginx.conf" failed (13: Permission denied)` на VM лабораторії. `bootstrap-lab.sh` працює з `umask 077`, тож git-клон мав файли `0600`, які Docker переносив в образи з непривілейованими користувачами. Тепер git виконується з `umask 022` (секрети `lab.env` і далі з `umask 077`), клон старого bootstrap відкривається на читання, а `deploy/lab/Dockerfile.web` і `deploy/lab/Dockerfile.sandbox` задають права читання явно.
- Тести: `tests/test_lab_supported_os.py` (реальний git-клон з `umask 077`). Аудит `audit/audit-1511.md`: знахідка Г4.

## ПРАВИЛЬНА НАЗВА: 0.0.3.85
- LAB (рішення власника 16.11.2026): мінімум RAM для встановлення через `bootstrap-lab.sh` — 4096 МБ (було 8192). VM з номінальними 8 ГБ бачить ~7,4 ГБ і раніше не встановлювалась.
- LAB (рішення власника 16.11.2026): кваліфікаційний діапазон RAM R1 — 4–8 ГБ (було 16–32 ГБ): `lab/qualification_run.py::EXPECTED_RAM_GB`, `docs/lab/lab-qualification.md`.
- Тести: `tests/test_lab_supported_os.py`. Аудит `audit/audit-1511.md`: рішення щодо RAM LAB.

## ПРАВИЛЬНА НАЗВА: 0.0.3.84
- Bootstrap (рішення власника 16.11.2026): на наявній інсталяції ролі визначає застосований план CORE `config/deployment-plan.json`, який пишуть майстер і екран «Ролі»; `.env` переписується під нього, про розбіжність виводиться попередження. Порядок джерел: `VERTEP_ROLE`/`VERTEP_ADDITIONAL_ROLES`, далі план, далі `.env`. Якщо обрані ролі відрізняються від плану (override автоматизації або вимкнена роль `gpu`), план перебудовується підписаним `runtime/deployment-plan.py::create_plan` зі збереженням engine runtimes.
- Bootstrap після запуску обраних сервісів видаляє контейнери сервісів, яких немає ні в ролях вузла, ні в застосованому плані. Виправлено ComfyUI вимкненої ролі `gpu`, що перезапускався по колу на VM без GPU. Сервіси engine runtimes (`moneyprinter`) зберігаються.
- LAB: `bootstrap-lab.sh` і кваліфікація R1 (`lab/qualification_run.py`) підтримують Ubuntu Server 24.04 і 26.04, як Vertep з 0.0.3.60; раніше LAB на 26.04 зупинявся з `Ubuntu Server 24.04 LTS is required`.
- Тести: `tests/test_bootstrap_gpu_detection.py`, `tests/test_bootstrap_role_in_wizard.py`, `tests/test_lab_supported_os.py`. Документація: `docs/installation.md`, `docs/lab/lab-qualification.md`. Аудит `audit/audit-1511.md`: реліз 0.0.3.83, оновлення VM без GPU, знахідки Г1–Г3.

## ПРАВИЛЬНА НАЗВА: 0.0.3.83
- Тести CI `fleet-persistence-runtime-acceptance`: `tests/test_update_standard_browser_e2e.py` чекає першого завантаження вкладки «Оновлення» до 30 с замість 5. Під час CI #453 runner був зайнятий Docker-контейнерами, і сторінка не встигла завантажитися. Локально на свіжій збірці Web блок з'являється за 0,25 с без помилок. Якщо тест впаде знову, повідомлення покаже адресу сторінки та помилки JavaScript.
- Аудит `audit/audit-1511.md`: приймання #490.

## ПРАВИЛЬНА НАЗВА: 0.0.3.82
- Бекапи (#490, `i.0.0.4.90`): вбудований `redis-cli BGSAVE` зберігає TLS для `rediss://` (`--tls`) і ACL-користувача з `REDIS_URL` (`--user`, після URL decoding). Пароль, як і раніше, передається лише через `REDISCLI_AUTH`. Тести: `tests/test_backup_commands_488.py`; документація: `docs/backup-restore.md`.
- Аудит `audit/audit-1511.md`: незалежна звірка #488 і перенесення залишку до #490.

## ПРАВИЛЬНА НАЗВА: 0.0.3.81
- Тести Browser E2E: `tests/test_node_process_acceptance.py` налаштовує вузол Publisher окремим ботом-публікатором `TELEGRAM_PUBLISHER_BOT_TOKEN` і Telegram-каналом бренду через `targets_readiness` (після var.0.0.4.86). Виправлено падіння кроку «Приймання HTTP corpus без secrets та disposable monitoring» для 0.0.3.80: вузол Publisher звітував «Жоден канал публікації не налаштовано».

## ПРАВИЛЬНА НАЗВА: 0.0.3.80
- Bootstrap (рішення власника 16.11.2026): на хості без NVIDIA/AMD GPU (наприклад, Hyper-V VM без passthrough) встановлення й оновлення проходять. Активну додаткову роль `gpu` (ComfyUI) bootstrap вимикає: прибирає її з `NODE_ADDITIONAL_ROLES` і `config/deployment-plan.json` разом із сервісами, можливостями й модулями, які давала лише вона, і продовжує з рештою ролей. Окремий GPU-вузол (`NODE_ROLE=gpu`) без GPU, як і раніше, завершується помилкою.
- Бекапи (#488, `i.0.0.4.88`): вбудовані `pg_dump`, `pg_restore` і `redis-cli BGSAVE` запускаються списком аргументів без shell. Пароль Redis передається через `REDISCLI_AUTH` і не потрапляє в argv. Override оператора `BACKUP_*_CMD` лишаються shell-рядками; у `BACKUP_REMOTE_CMD` шлях snapshot підставляється через `shlex.quote`.
- Документація: `docs/installation.md`, `docs/backup-restore.md`; аудит `audit/audit-1511.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.79
- Telegram (#486, `var.0.0.4.86`): вхідний бот запитів і публікація в канал розділені. Публікацію виконує окремий бот `TELEGRAM_PUBLISHER_BOT_TOKEN` (секрет `telegram_publisher_bot_token`). Канал Telegram тепер ціль публікації бренду — `Channel` типу `telegram` з `@назва` або числовим ідентифікатором. Загальне налаштування `telegram_channel_id` прибрано без автоматичної міграції: поки бренд не має увімкненого Telegram-каналу, публікація в Telegram має статус `NOT_CONFIGURED`. Задача публікації отримує лише токен бота-публікатора, токен вхідного бота їй недоступний. Readiness перевіряє право бота публікувати в кожному каналі брендів.
- Персонажі (#485, `i.0.0.4.85`): за рішенням власника видалено неповний тестовий персонаж `characters/char-contract/`; тест перевіряє, що всі персонажі в каталозі повні.
- Реліз (аудит 15.11, P3): `scripts/release.py` передає workflow `expected_sha`, і реліз зупиняється, якщо `main` змінився після перевірки gate. Release workflow публікує SBOM окремим asset `sbom-<версія>.cdx.json` (входить у `SHA256SUMS`). Якщо використано `skip_tests`, опис Release отримує позначку про пропущені тести.
- Publisher readiness (аудит 15.11, P3): `GET /api/tasks/publisher-readiness` працює через `providers.publisher()` (`PublisherProvider.readiness`), а не напряму через `PUBLISHERS`.
- Документація: таблиця `docs/core-generation-gate.md` §5 посилається на функції замість застарілих номерів рядків.
- Аудит `audit/audit-1511.md`: рішення власника щодо семи знахідок P3; `shell=True` у бекапах винесено в #488.

## ПРАВИЛЬНА НАЗВА: 0.0.3.78
- mTLS (#484, `i.0.0.4.84`): за `NODE_MTLS_REQUIRED=true` вузол автентифікується лише власним credential разом із перевіреним сертифікатом; спільний `NODE_API_TOKEN` у цьому режимі не приймається. Без mTLS спільний токен лишається сумісним fallback.
- Персонажі (#485, `i.0.0.4.85`): новий job через API чи Telegram за явним ID неповного персонажа (без усіх файлів §3.2) відхиляється з 422; читання наявних job не змінено; тестові фікстури доповнюють персонажів через `tests/character_files.py`.
- Bootstrap: першим етапом під час першої інсталяції запитує, що встановити — Vertep чи лабораторію Vertep (LAB); на сервері з уже встановленим Vertep або LAB оновлює встановлений продукт без питань; для автоматизації — `VERTEP_INSTALL_TARGET=vertep|lab`, без термінала ставиться Vertep.
- Bootstrap: роль із ComfyUI на хості без NVIDIA/AMD GPU (наприклад, Hyper-V VM без passthrough) одразу завершується зрозумілою помилкою замість циклічного перезапуску ComfyUI до таймауту health check; автоматичного переходу на CPU немає.
- CI `ubuntu-bootstrap-lifecycle`: прибрано тимчасовий виняток 0.0.3.77 — після публікації другого Release проба відкату знову обов'язкова.
- Аудит `audit/audit-1511.md`: незалежна звірка #469–#483 і перенесення залишків до #484/#485.

## ПРАВИЛЬНА НАЗВА: 0.0.3.77
- CI `ubuntu-bootstrap-lifecycle`: тимчасовий виняток, погоджений власником 15.11.2026 — коли на GitHub опублікований лише встановлений Release, проба відкату B3 у `scripts/qualify_ubuntu_bootstrap.py` звітує `NOT_RUN` (`result: PARTIAL`, `not_run: ["failure_rollback"]`, `temporary_exception: true`) замість FAIL; решта кроків job обов'язкові, інші помилки й далі дають FAIL. Виняток розриває замкнене коло «release gate потребує зеленого CI — CI потребує другого опублікованого Release» і буде прибраний після публікації наступного Release.
- Тести: `tests/test_qualify_ubuntu_bootstrap.py` перевіряють вибір release для проби відкату та вузькість винятку.

## ПРАВИЛЬНА НАЗВА: 0.0.3.76
- Update agent: поки в групі fenced-оновлення лишаються живі процеси, SIGTERM групі повторюється на кожному кроці очікування — сигнал, втрачений між fork і exec дочірнього процесу (спостерігалось під qemu-user на arm64 CI), більше не дає онуку пережити fence до SIGKILL і записати відкладений побічний ефект; zombie-процеси не вважаються живими. Виправлено плаваюче падіння `test_run_fenced_kills_child_processes_of_apply` (CI `bootstrap-lifecycle-acceptance (arm64)`).
- Тести: `tests/test_update_agent_kill_scope.py` моделює втрачений SIGTERM і zombie-процес групи.
- Аудит `audit/audit-1511.md`: додано незалежну звірку #469–#483.

## ПРАВИЛЬНА НАЗВА: 0.0.3.75
- Тести Browser E2E: `tests/media_harness.py` створює повного тестового персонажа (усі файли §3.2), тож після i.0.0.4.76 він знову з'являється в `GET /api/characters`; виправлено падіння `tests/test_media_browser_e2e.py` (Browser E2E для 0.0.3.74).
- Тести CI `local-contracts`: `tests/test_workflow_http_process.py` і `tests/test_workflow_backup_execution.py` очікують поетапну генерацію сценарію (Structure + запит на кожну сцену, #465) через `staged_requests()` замість одного LLM-запиту на script-задачу.

## ПРАВИЛЬНА НАЗВА: 0.0.3.74
- TTS (#470, `i.0.0.4.70`): preview і synthesis голосу виконуються через Worker dispatch — job-less задача `voice_preview` (`core/voice_dispatch.py`), Voice Worker повертає audio з `audio_contract/v1`; без готового Voice Worker — 503, timeout — 504, помилка Worker — 502, fallback у CORE немає; `synthesize_voice` прибрано з CORE.
- CORE Generation Gate (#471, `i.0.0.4.71`): gate виявляє `synthesize_voice` і Worker-виконавці, `with ... as`, `importlib`/`__import__`/`getattr`, прямі HTTP inference-запити; allowlist прив'язано до enclosing function, shared implementation `core/gpu/backends.py` — лише за умови імпорту тільки Worker; межі статичного аналізу описано в `docs/core-generation-gate.md`.
- mTLS (#472, `i.0.0.4.72`): `deploy/proxy.conf` і шаблон передають `X-Vertep-Client-DN/Serial` в усіх locations лише з перевіреного TLS-сертифіката; приймання на реальному nginx (`tests/test_proxy_client_identity.py`).
- Text Worker (#474, `i.0.0.4.74`): timeout задачі — загальний бюджет генерації сценарію; перед структурою, сценою й повтором перевіряються скасування, втрата lease і залишок бюджету.
- Персонажі (#475, `i.0.0.4.75`, #476, `i.0.0.4.76`): `did_samogon` прибрано з runtime-коду, default — з `DEFAULT_CHARACTER` (Telegram — `TELEGRAM_DEFAULT_CHARACTER`), без нього — зрозуміла помилка; неповний персонаж не показується готовим (перелік, Telegram, default); тест більше не пише в `characters/`.
- CORE (#477, `i.0.0.4.77`): хешування артефактів і storage-probe у `system_test`, запис upload/import/logo та CSR first-run винесено з event loop; хешування потокове.
- Release history (#478, `i.0.0.4.78`): відновлено `releases/0.0.3.65.md`, а також відсутні `releases/0.0.3.7.md` і `releases/0.0.2.91.md` з позначкою пізнього відновлення; історію, SHA і tags не змінено.
- LLM readiness (#479, `i.0.0.4.79`): спільне правило `backend_readiness()` для `provider_matrix` і активації конфігурації на Worker — невідомий backend не маскується під Ollama, openai без ключа не вважається застосованим.
- ScriptAgent (#480, `i.0.0.4.80`): метадані структури перевіряються контрактом Assembly до генерації сцен; `duration: null` не викликає перегенерації; `task.prompt` — додатковий brief.
- LAB context (#481, `i.0.0.4.81`): ліміти читання й переліку діють під час збору; `code_examined` лише для непорожнього вмісту; у `files_read` додано `total_bytes` і `empty`.
- Безпека (#482, `i.0.0.4.82`): `Secure` для cookies за HTTPS; `secret-store.key` створюється з 0600 від початку; ліміт спроб setup-токена — на реального клієнта за `X-Real-IP` від довіреного proxy (`TRUSTED_PROXY_HOSTS`) плюс загальна стеля `SETUP_RATE_LIMIT_GLOBAL_PER_10_MINUTES`.
- Update agent: скасування fenced-оновлення сигналізує лише групу дочірнього процесу через `os.killpg`; прибрано `kill -SIG -PGID`, який у procps-ng 4.0.4 надсилав сигнал усім процесам користувача.
- Auth: Worker-маршрути `publisher-readiness`, `model-progress`, `watchdog/report`, `nodes/{id}/self-test` доходять до власної перевірки токена вузла при увімкненій сесійній автентифікації.
- Bootstrap: `DEFAULT_CHARACTER`, переданий під час встановлення, записується в `.env`.
- Тести (#483, `i.0.0.4.83`): `test_worker_loop_survives_a_disowned_task` більше не підміняє глобальний `time.sleep`; нові тести для кожної зміни; додано аудит `audit/audit-1511.md`; `.gitignore` ігнорує локальні `.swarm/` і `.claude-flow/`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.73
- Text Worker (#465, `i.0.0.4.65`): production task `script` виконує Structure → Scenes → Assembly — окремий запит структури, окремий запит на кожну сцену, збирання через `normalize_script`/`ScriptDocument`; невалідна сцена перегенеровується окремо до `SCRIPT_SCENE_MAX_ATTEMPTS` (типово 3), помилки структури/сцени/backend не маскуються; конфіг персонажа й `revision` передаються в кожен етап.
- Provider Layer (#466, `i.0.0.4.66`): `execute_script()` викликає `providers.llm()` замість прямого Ollama; `DefaultLLMProvider` обирає backend за `VERTEP_LLM_PROVIDER` для кожного task; непідтримуваний backend або OpenAI-сумісний без ключа дає явну `LLMBackendError` без переходу на Ollama чи demo; Worker відхиляє доставку непідтримуваного `VERTEP_LLM_PROVIDER` як невдалу активацію.
- LAB (#467, `i.0.0.4.67`): відповідь `lab/role_service.py` містить `report_only`, `code_examined`, `files_read` і `limitations` (недоступна робоча копія, лише перелік файлів, відсутні/відхилені шляхи, обрізання контексту); межі перевірки передаються в prompt; звіт моделі не є доказом PASS.
- LAB API (#468, `i.0.0.4.68`): блокуючі виклик моделі та читання робочої копії в `/invoke` виконуються поза event loop; контракт `/invoke` не змінено.
- Тести: `tests/test_script_stages.py`, `tests/test_script_llm_provider.py`, `tests/test_lab_report_context.py`, `tests/test_lab_role_service_concurrency.py`, `tests/script_llm_stub.py`; Ollama stubs process-тестів відповідають поетапно. Документація: `docs/content-pipeline.md`, `docs/providers.md`, `docs/lab.md`; додано звіт аудиту `audit/audit-1311.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.72
- Рефакторинг (#447, крок 4): `core/telegram/handlers.py` (2105 рядків) розділено на `handlers` (маршрутизація callback/повідомлень і polling, реекспорт), `common` (спільні помічники, `_call_core_api`, стан), `status` (статус і звірка операцій), `system_ops` (меню `sys_*` і dispatch-таблиця) та `job_callbacks` (callbacks job); поведінка не змінювалась.
- Рефакторинг (#447, крок 5): з `worker/service.py` винесено `worker/model_commands.py` (каталог і команди моделей), `worker/enrollment.py` (CSR, enroll, renew) та `worker/node_role.py` (роль і capabilities); `worker.service` реекспортує ці імена, `python -m worker.service` не змінився.
- Рефакторинг (#447, крок 6): inline-шаблон `job-detail.component.ts` винесено в `job-detail.component.html`; скомпільований chunk ідентичний попередньому.
- Рефакторинг (#447, крок 7): `web-v2/src/app/core/models.ts` розділено на `core/models/domain.ts`, `operations.ts`, `dto.ts` з реекспортом через `core/models.ts`; вихід збірки ідентичний попередньому.
- Тести: додано `tests/telegram_patching.py` (`patch_telegram` підміняє залежність у кожному Telegram-модулі); підміни команд моделей спрямовано на `worker.model_commands`; тести беруть `core.operations`, `core.runtime_identity`, `core.pipeline`, `httpx` напряму, а не через `core.telegram.handlers`; оновлено посилання в `docs/acceptance/mpt-composition-acceptance.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.71
- Рефакторинг (#447, крок 2): `task_result` у `core/api/tasks.py` (876 рядків) розкладено на маршрутизатор і окремі обробники результатів у новому `core/api/task_results.py` (`image_storyboard_result`, `storyboard_result`, `script_result`, `assembly_result`, `publish_result`, `tts_result`, `scene_result`, `_text_task_lease`); перевірка токена, claim і renew лишились у `tasks.py`; поведінка не змінювалась.
- Рефакторинг (#447, крок 3): `core/api/job_helpers.py` (2375 рядків) розділено на пакет `core/api/job_helpers/` за доменами (`common`, `assembly`, `scene_tasks`, `tts`, `script`, `publish`, `recovery`, `dispatch`, `actions`); пакет реекспортує всі попередні імена, поведінка не змінювалась.
- Тести, що підміняли `store`, `task_queue`, `workflow_registry` чи helper-функції, тепер патчать доменний модуль; allowlist `test_core_generation_gate` вказує на `core/api/job_helpers/script.py`; оновлено посилання в `docs/core-generation-gate.md`, `docs/content-pipeline.md`, `docs/acceptance/voice-publisher-acceptance.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.70
- Рефакторинг: `adapters/providers/video_engines.py` розділено на пакет `adapters/providers/video_engines/` (`native`, `remote`, `moneyprinter`, `contract`, `unsupported`, `_media`); публічні імена `NativeVertepEngine`, `RemoteVideoEngine`, `MoneyPrinterEngine`, `UnsupportedVideoEngine` збережено, поведінка не змінювалась. Оновлено посилання в `docs/acceptance/mpt-composition-acceptance.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.69
- Browser E2E 0.0.3.68: приймання провайдерів обирає зовнішній MoneyPrinterTurbo явно; перевірку FFmpeg для Native перенесено в read model CORE, тож активація на Worker не залежить від FFmpeg на його хості, а повернення на Vertep Native не блокується готовністю.
- Security (#463): пошкоджений запис адміністратора з майстра першого запуску більше не обриває вхід `KeyError`; індикатор і фактичний вхід через `ADMIN_PASSWORD` узгоджені.
- Web UI (#464): збереження налаштувань публікації має межу очікування 30 с; завислий запит завершується локальним повідомленням про невідомий результат, без втрати вводу, з можливістю повтору; пізня відповідь не підміняє форму.

## ПРАВИЛЬНА НАЗВА: 0.0.3.68
- CI 0.0.3.67: CORE стартує поряд зі старшим пакетом `worker` (лінивий імпорт `voice_catalog`); `vertep remove` відхиляє системний root за префіксом до звернення до файлової системи, без `PermissionError`; Browser-тести оновлено під UI #450/#456.
- Security (#457): стан адміністратора визначається за джерелами автентифікації (майстер першого запуску, сховище користувачів з роллю admin, `ADMIN_PASSWORD`); пошкоджений hash не вважається налаштованим; UI показує джерело й пояснення.
- Web UI (#458): повноекранний spinner лише для запитів із `BLOCKING_REQUEST`; фоновий polling `/api/status` більше не блокує сторінку; виправлено розмір spinner.
- Реальні тести (#460): у реєстр додано #459; дата ручної звірки показується як знімок, а не синхронізація; `--check-open-ir` звіряє реєстр із відкритими Issues у GitHub.
- Ollama (#461): відновлено отримання встановлених моделей і локальне видалення (відсутній імпорт `_internal_api`); відмова списку відрізняється від порожнього списку й відсутності локальної Ollama.
- Відеодвижки (#462): рішення власника видалити ShortGPT замість локальної інтеграції записано в `docs/acceptance/video-engines-456.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.67
- Реальні тести (#451): каталог сценаріїв позначено як локальний; `IR_COVERAGE` зіставляє всі відкриті real-server Issues з покриттям сценаріями. Auto-close закриває Issue лише за повного покриття, тож часткові сценарії результат публікують, але широкий `ir` не закривають. UI показує критерії сценарію та Issues без сценаріїв.
- Security (#452): Browser-перевірка геометрії SHA-256 у картці сертифікатів на ширинах 1440/900/375/640 px без накладання на «Інтеграції».
- Налаштування (#453): облікові дані соцмереж перенесено до «Публікації» з групуванням за платформою; «Ключі інтеграцій» містять ключі сервісів Vertep. Токен Telegram-бота один для керування й публікації в канал і змінюється в одному місці.
- Ollama (#454): каталог моделей для завантаження (`core/ollama_catalog.json`, теги й розміри звірено з реєстром Ollama, `scripts/verify-ollama-catalog.py`); перевірка назви, окремі причини помилок, повтор саме завантаження; встановлені моделі показано окремо від каталогу.
- TTS (#455): голоси з читабельними назвами замість `[object Object]`; `default` — голос рушія за замовчуванням, тож проходить і self-test ролі Voice; швидкість у словах за хвилину з межами runtime; причина помилки прослуховування читається з аудіо-відповіді.
- Відеодвижки (#456): ShortGPT видалено; збережений вибір `shortgpt` відхиляється без переходу на Native. Локальний MoneyPrinterTurbo вмикається з UI без адреси й токена: runtime і локальний Worker зі складанням додаються до плану розгортання штатним executor. Готовність Native перевіряє FFmpeg у CORE; UI розрізняє чернетку й застосований движок.

## ПРАВИЛЬНА НАЗВА: 0.0.3.66
- Відновлено ознаку виконуваного файла (100755) для `bootstrap.sh`, `install.sh`, `scripts/vertep`, `installer/detect-gpu.sh`, `installer/install-comfyui.sh`, `installer/preflight.sh` та `installer/roles/*.sh`, знятої в 0.0.3.65; вміст файлів не змінювався.
- Причина: GitHub Desktop у Windows працював із клоном у файловій системі WSL з `core.filemode=true` і показував права як зміни. Для цього клону встановлено `core.filemode=false`; права файлів у Git задаються явно.

## ПРАВИЛЬНА НАЗВА: 0.0.3.65
- Помилково знято ознаку виконуваного файла (100755 → 100644) з 11 shell-скриптів інсталятора й CLI; вміст файлів не змінювався. `VERSION`, `CHANGELOG.md` і release notes у commit не оновлено. Виправлено в 0.0.3.66.

## ПРАВИЛЬНА НАЗВА: 0.0.3.64
- Health (#449): у журнал `health-history.jsonl` записуються лише нездорові події; ротація раз на UTC-добу (попередній день у `.jsonl.1`, старіший знищується), журнал попереднього формату один раз фільтрується до несправностей. Сторінка «Стан системи» показує «Несправності за останню добу»: повтори опитування однієї несправності згортаються в інцидент, окремі інциденти з перервою понад 60 секунд показуються окремо (`GET /api/health/history?changes=10`).
- Майстер (#445): службове поле `selected_roles` більше не показується як перевірка з помилкою на кроці Health Check.
- vertep remove (#446): видаляються лише Docker images, принесені Vertep (знімок наявних images до першого pull; без запису походження — лише images підписаного `images.json`); `--resume` через CLI знаходить незавершений журнал; після purge прибирається порожній layout і root; повторна інсталяція на збережених даних зберігає installation ID, bootstrap відмовляє при незавершеному видаленні.
- Документація (#448): правило виправлення після невдалого release узгоджено з AGENTS.md §2.18.

## ПРАВИЛЬНА НАЗВА: 0.0.3.63
- Health (#449): відокремлено метадані від перевірок, локалізовано стани й причини, додано компактну історію змін без переписування минулих відмов.
- Ролі (#450): polling і reload відновлюють requested/applied/runtime-стани, показують етапи й помилки executor; додано ідентифікацію запитів, захист від конфліктів і перевірки готовності.
- Додано локальну команду vertep remove (#446) для runtime з ownership inventory: dry-run, підтвердження hash, окремий purge даних, захист спільних ресурсів, журнал і продовження після переривання. Legacy без inventory та спільні пакети автоматично не видаляються; повне Ubuntu/systemd-приймання не виконано.
- Документація (#448): розділено правила, актуальні настанови, acceptance, LAB і архіви; збережено нормативні §0–§4 та §16, виправлено застарілі описи й посилання.
- Bootstrap залишає вибір ролей майстру; CORE перевіряє Voice/Publisher за адресами служб; після завершення майстра запускається Telegram polling.
- DEMO_MODE вимкнено за замовчуванням; внутрішні Dispatcher/Scheduler запити автентифікуються ключем; Telegram readiness враховує налаштований канал; ComfyUI frame fallback збирає відео через FFmpeg.
- LAB перевіряє відповідність evidence ідентифікатору Issue; перенесений залишок закривається як not_planned, а не completed.
- Реальні тести показують прив’язку сценаріїв до Issues; оновлено каталог кваліфікації, навігацію ключів інтеграцій, повторне завантаження моделей і відображення довгих fingerprints у Security.
- Додано API/executor, Docker і Browser перевірки та виключено локальні Browser-артефакти з Git.

## ПРАВИЛЬНА НАЗВА: 0.0.3.62
- CI: тест `tests/test_setup_control_readiness.py` перевіряє HTML сторінки `/setup` лише за наявності збірки `web-v2`; у `local-contracts` збірки немає, тому сторінка повертала 404. Решта перевірок готовності CORE без GPU незмінна, сам майстер перевіряє Browser E2E.

## ПРАВИЛЬНА НАЗВА: 0.0.3.61
- Розділено готовність CORE для керування та повну готовність вибраних ролей: несправна GPU-служба не блокує доступ до початкового майстра й адміністративного відновлення.
- Bootstrap першої інсталяції використовує control health gate для сумісного signed runtime; оновлення налаштованих інсталяцій і старі runtime зберігають повну перевірку ролей.
- У майстрі додано явний вибір додаткових ролей CORE та можливість прибрати недоступну роль до завершення налаштування; додано API, shell і Browser перевірки.

## ПРАВИЛЬНА НАЗВА: 0.0.3.60
- Інсталятори підтримують Ubuntu Server 24.04 та 26.04: окремі package pins Docker/Compose, тести вибору платформи та захист від встановлення Noble ROCm на 26.04.
- Browser E2E #354: оновлено очікування локалізованого Health Check та OPTIONAL для невибраної Ollama; стенд перевірки віддалених ролей більше не успадковує локальні GPU/Voice ролі сценарію перемикання провайдерів. Видача задачі сценарію перевіряється після появи `script_task_id`.
- CI #435: зареєстровано route `/api/setup/selection` у контрактному тесті, додано коди нових API-помилок та українські й англійські тексти; перевірку маніфесту узгоджено з читабельним підсумком майстра.
- Bootstrap зупиняє автоматичні triggers до перевірки активних executor-ів, після перевірки можливостей середовища. Вибір host units і health endpoint узгоджено з конкретним signed runtime: старий реліз не потребує нових observer-артефактів, а неповний новий контракт не дозволяє перейти на legacy liveness.
- Додано позитивні й негативні тести контракту bootstrap для старого, нового та неповного runtime; збережено перевірки підписів і контрольних сум.

## ПРАВИЛЬНА НАЗВА: 0.0.3.59
- Майстер першого запуску: обладнання, підсумок інсталяції та реквізити підключення показуються читабельними полями замість JSON; сертифікат і контрольна сума згорнуті, повні дані залишаються доступними для завантаження.
- Health Check (#445): спільна готовність API, майстра та container healthcheck враховує вибрані ролі й backend; невибрані служби OPTIONAL, відмова потрібної залежності блокує завершення. Додано підготовку служб через наявний deployment executor, повторні перевірки без втрати форми й локалізовані причини помилок.
- Додано штатний host probe Docker і GPU runtime з атомарною публікацією результату та перевіркою його свіжості; CORE читає результат через read-only mount без Docker socket. GPU обчислення перевіряються в ComfyUI runtime без вимоги nvcc; окремо перевіряються Worker enrollment і self-test.
- Bootstrap відмовляє до змін без активного systemd або при несправному наявному Docker/Compose; працездатний runtime зберігається. Observer і його units включено в підписаний runtime bundle та штатне оновлення; описано підтримувані режими й обмеження.
- GPU inventory публікується до запуску й очікування готовності Worker; self-test додаткової GPU ролі CORE виконує GPU workflow. Додано автоматизовані перевірки failure/recovery, контракту артефактів і Browser-сценарію майстра.

## ПРАВИЛЬНА НАЗВА: 0.0.3.58
- CI (#443): при ручному запуску паралельний прогін `local-contracts` повторюється вдруге, виконується послідовний; записуються час, середовище й `--durations=25`, усі JUnit і звіт зберігаються в артефакті `serial-parallel-compare-<SHA>`.
- `scripts/compare_junit.py`: підсумки кожного прогону, окремий список пропусків цілих модулів, порівняння кількох прогонів з першим.

## ПРАВИЛЬНА НАЗВА: 0.0.3.57
- CI: тест обробки тексту через Redis (`tests/test_text_redis_process.py`) чекає, доки в job з'явиться ідентифікатор задачі сценарію, а не лише статус `SCRIPT_QUEUED`; усунуто випадкове падіння `media-acceptance`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.56
- Browser E2E: тест семи ролей (`tests/test_node_process_acceptance.py`) задає канал публікації Telegram і підставну відповідь `getChatMember` (адміністратор із правом публікації), як вимагає перевірка готовності каналу з 0.0.3.53.

## ПРАВИЛЬНА НАЗВА: 0.0.3.55
- Один вузол більше не може отримати дві задачі при одночасних запитах: видача задач вузлу виконується під замком (`core/api/tasks.py`).
- Якщо CORE зупинився між постановкою задачі сценарію в чергу і збереженням її id, після перезапуску сценарій ставиться в чергу знову (`core/lifecycle.py`).
- Скрипт порівняння прогонів #439 (`scripts/compare_junit.py`) ігнорує суфікс груп xdist і пропуски цілих модулів.
- `.gitignore`: виключено `/.angular/cache`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.54
- CI: при ручному запуску додано послідовний прогін тестів і порівняння з паралельним тест у тест (`scripts/compare_junit.py`, #439).

## ПРАВИЛЬНА НАЗВА: 0.0.3.53
- Telegram: канал готовий до публікації лише для власника каналу або адміністратора з `can_post_messages=true`; учасник, обмежений бот, адміністратор без права й нечитана відповідь — не готові. Вузол із власним токеном перевіряє канал, налаштований у CORE (`targets` у `/api/tasks/publisher-readiness`) (#440).
- Панель: `/api/status` більше не чекає Telegram `getMe`; ім'я бота береться з пам'яті й оновлюється у фоні раз на 10 хвилин.
- Стан підключень: плитки зелені, жовті або червоні за станом.
- Ролі: позначка одразу показує, що зміниться; після збереження вибір тримається до застосування.
- Меню: групи «Контент», «Система», «Налаштування» без повторів назв; додано «Стан системи», «Логи», «Движок відео», «Режим workflow».
- Windows: запис файлу стану повторюється, поки інший процес тримає файл відкритим; тести повертають середовище процесу після себе; тест конфігурації CI для завдань `fleet` (#439).

## ПРАВИЛЬНА НАЗВА: 0.0.3.52
- Тести: `test_update_timeout_rolls_back_and_reports_correlated_error` повернуто під власним ID, бо перевірка встановлення (`bootstrap-lifecycle-acceptance`) вимагає його за назвою; випадок збою перевірки здоров'я винесено в окремий `test_failed_health_check_rolls_back` (#415).

## ПРАВИЛЬНА НАЗВА: 0.0.3.51
- Оновлення більше не чекає на job, задача якої стоїть у призупиненій черзі чи яка чекає затвердження: перевірка готовності чекає лише на підготовку job у CORE, задачі у виконанні та зайняті вузли; такі job повертаються в полі `waiting_jobs` і продовжуються після оновлення.
- Список job: у колонці «Дії» додано «Редагувати», «Пауза», «Продовжити» і «Скасувати» за правилами сторінки job.
- Тести: одночасні запити задач на справжньому процесі CORE із Redis і порядок після справжнього перезапуску CORE (#438); відкат після збою перевірки здоров'я (#415); `test_provider_switch` чекає запуску CORE за прапорцем замість опитування `/api/health`, з 35 до 2–3,5 с на тест (#413).
- Документація: затверджена схема наскрізного циклу лабораторії `docs/lab-issue-cycle.md` (#398).

## ПРАВИЛЬНА НАЗВА: 0.0.3.50
- Перевірка Telegram-каналу: готовність вимагає заданий канал і право бота публікувати в ньому.
- Панель показує числа ресурсів і лічильники за форматом вибраної мови.
- `.env.example`: `REQUIRE_OFFLINE_ROOT=false` до перевірки на сервері; виправлено приклад ротації ключів.
- CI: виправлено імітацію `/api/settings/dispatch` у Browser E2E і вибір реліза для перевірки відкату в `ubuntu-bootstrap-lifecycle`.
- Тести: одночасні запити задач, порядок після перезавантаження сховища CORE, справжнє завантаження копії в браузері, успіх оновлення лише за робочих CORE, PostgreSQL і Redis.

## ПРАВИЛЬНА НАЗВА: 0.0.3.49
- Оновлення: кнопка «Перевірити оновлення»; «ОНОВИТИ» активна лише після успішної перевірки, яка знайшла новіший реліз.
- Адмінпанель: плитки в розділах «Секрети», «Система», «Інтеграції», «Ролі», «Безпека», `VertepTelegramBot`, «Моделі»; вкладка Telegram перейменована.
- Адмінпанель: перекладено статуси й тексти сервера; дані сертифіката показано таблицею; кнопка вибору файла має вигляд кнопки; зрозумілі підписи секретів.
- Дашборд: після відсотків ресурсів показано використане й загальне значення.
- Завдання: у списку є колонка «Тема».
- Dispatcher: час черги між ідентичними вузлами задається у вкладці «Система» (#432).
- API: помилки перевірки даних (422) мають код `validation_error` (#436).
- Оновлення: `rollback_safe: true`, відкат цієї версії не відновлює базу з копії.
- Виправлено падіння сторінки оновлення при неповній відповіді `readiness`; ім'я файла завантаженої резервної копії.
- Тести: `web-v2/tests` запускаються в Browser E2E; додано перевірки перекладу з даними й Docker-тести відкату старої та пошкодженої копії; більше тестів у групі `together` (#413, #427, #436).
- Видалено невикористаний `uk.pipe.ts`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.48
- CI: встановлення пакетів `media-acceptance` винесено в окремий крок із лімітом 12 хв, повторами й видимим виводом; ліміт завдання підвищено до 30 хв.

## ПРАВИЛЬНА НАЗВА: 0.0.3.47
- Тести: `CHARACTERS_ROOT`, `BRANDS_ROOT` і `WORKFLOWS_ROOT` відновлюються після кожного тесту, щоб зміна в одному тесті не впливала на наступні.

## ПРАВИЛЬНА НАЗВА: 0.0.3.46
- CI: `test_core_rollout_coordinator.py` перенесено з `local-contracts` у `fleet-cancel-path-acceptance`, бо зупинки машини збігалися в часі з цими тестами. Причину не доведено.

## ПРАВИЛЬНА НАЗВА: 0.0.3.45
- Тести: перевірка вузла Publisher використовує контрольований Telegram і більше не звертається до YouTube.
- Тести: сценарії переривання оновлення враховують зашифровану копію, бо незашифрована робоча копія існує лічені миті.
- Тести: виправлено маніфест у перевірці відкату для `rollback_safe=true`.
- CI: `local-contracts` записує сигнали, пам'ять, диск та імена тестів, щоб встановити причину зупинки машини.

## ПРАВИЛЬНА НАЗВА: 0.0.3.44
- Майстер першого запуску перенесено в `web-v2`; інтерфейс `/v1` і каталог `web/` прибрано (#430).
- Адмінпанель: перемикач УК/EN, збереження вибору, переклад текстів, дати за мовою (#433, #434).
- API: помилки містять машинний код, панель показує текст вибраною мовою; `detail` не змінено (#435).
- GPU: автоматичного перемикання провайдера немає, збій створює сповіщення про потребу перезапуску (#431).
- Dispatcher: пріоритети вузлів прибрано, між ідентичними вільними вузлами задачі йдуть по черзі (#432).
- Оновлення: створення job заблоковано на весь час оновлення; копія зашифрована до того, як стає ціллю відкату (#427).
- Web: на вхід веде лише 401 або відповідь без коректної identity; додано браузерні перевірки (#428).
- Publisher: готовність каналу перевіряється запитом читання до платформи; додано офіційні посилання (#429).
- Runtime bundle містить відкриті кореневі ключі й відхиляє приватні (#426).
- CI: перевірка Ubuntu чекає завершення watchdog перед запуском bootstrap.

## ПРАВИЛЬНА НАЗВА: 0.0.3.43
- Worker: панель показує причину, чому несумісний Worker не отримує задач (#415).
- Тести: групування `xdist` у `conftest.py` тепер справді діє; раніше мітку ставили запізно, і тести Redis та процесні тести заважали одне одному (#413).
- Тести: `test_runner_browser_e2e` чекає перший клік до 120 с, бо під навантаженням сторінку довго закриває індикатор завантаження.
- CI: `fleet-rollout-acceptance` розбито на дві паралельні частини, усі 7 тестів збережено, звіт `criterion-390` читає обидві (#413).
- Оновлення: додано метадані кореневого ключа й відкриті ключі в `installer/root-keys` із дозволом для робочого ключа `release-1` (#418). `REQUIRE_OFFLINE_ROOT` лишається вимкненим.

## ПРАВИЛЬНА НАЗВА: 0.0.3.42
- Тести: файл `test_queue_redis_contract` виконується в одному потоці, бо його тести очищають спільну базу Redis.
- Тести: перевірка перехоплення lease записує файл атомарно й більше не читає його порожнім.
- CI: `qualify_ubuntu_bootstrap.py` пише журнал `bootstrap.sh` построково з часом і зупиняє запуск через 45 хв, щоб докази зберігалися навіть при зависанні.

## ПРАВИЛЬНА НАЗВА: 0.0.3.41
- Оновлення: очищення старих копій більше не завершується помилкою, коли останньою в переліку є поточна копія.
- Publisher: тимчасовий збій CORE не знімає готовність вузла, якщо токен задано на самому вузлі.
- CI: браузер Playwright кешується в `fleet-persistence-runtime-acceptance` і Browser E2E.
- Тести: додано браузерні перевірки завантаження копій і блокування перемикача workflow; оновлено перевірку семи ролей.

## ПРАВИЛЬНА НАЗВА: 0.0.3.40
- Worker: вузол без поля `worker_api` більше не вважається несумісним; у 0.0.3.39 такі вузли не отримували задач.
- Backup: у розділі «Бекапи» є завантаження зашифрованої копії для адміністратора та нагадування про окреме зберігання ключа.
- Workflow: повернення до статичного режиму заборонене, поки є незавершені завдання динамічного режиму.
- Оновлення: генератор метаданих додає робочий ключ релізу за відкритою частиною й відмовляється зберігати приватні ключі в git-проєкті; маніфест оновлення містить `key_id`; документ церемонії виправлено.
- CI: `local-contracts` виконується в два потоки; `media-acceptance` має докладний вивід і таймер зависань.

## ПРАВИЛЬНА НАЗВА: 0.0.3.39
- Publisher: заглушки `publisher_service` прибрано; self-test перевіряє готовність каналів через CORE без публікації та без передачі секретів; вузол без налаштованого каналу не вважається готовим.
- Оновлення: оновлення на CORE приймається лише після відповіді CORE, PostgreSQL і Redis; Worker із несумісним контрактом не отримує задач.
- Копії перед оновленням: шифрування, окремий ключ `.update-backup.key`, очищення старих копій; пароль Redis не передається в командному рядку.
- Threads: адреса API `graph.threads.com`; статус контейнера опитується раз на хвилину; Facebook не робить зайвого запиту посилання.
- Тести: цикл Worker цілком, справжні `pg_dump`/`pg_restore` і стан запуску на PostgreSQL; `local-contracts` у CI виконується паралельно.

## ПРАВИЛЬНА НАЗВА: 0.0.3.38
- Оновлення: агент на хості знову звертається до CORE через HTTPS-проксі, бо `CORE_ADDRESS` є адресою всередині мережі Docker.
- Тести: перевірка повторної публікації рахує лише завантаження, а не запит посилання на пост; тест Update Center не вимагає CORE на тимчасовому хості.

## ПРАВИЛЬНА НАЗВА: 0.0.3.37
- Оновлення: перевірка здоров'я після rollback шукає CORE за тією самою адресою, що `scripts/vertep`, зокрема з `.env`; відкат на worker-вузлі не залежить від доступності CORE.
- Publisher: токен, заданий в оточенні вузла, не запитується в CORE.
- Адмін-панель: у бокове меню додано пункт «Публікація».
- Секрети: додано перевірку на справжньому PostgreSQL (#412).
- Тести: оновлено сценарії під нову поведінку; додано паралельний запуск `pytest -n 8 --dist loadgroup` і `requirements-dev.txt` (#413).

## ПРАВИЛЬНА НАЗВА: 0.0.3.36
- Оновлення: створення job заблоковано в `UPDATING` і `RECOVERING`, зокрема через Telegram; rollback стирає БД лише для релізу з `rollback_safe=false`.
- Worker: `update-agent.py` став єдиним виконавцем оновлення і не чекає drain на worker-вузлах; `worker_update.py` і його units видалено.
- Publisher: Telegram виконується Worker-ом; Instagram завантажує файл без публічної адреси; Threads отримує підписане посилання з обмеженим строком; Instagram, Threads і Facebook читають посилання на пост з API; збій читання посилання не спричиняє повторну публікацію.
- Адмін-панель: новий розділ «Публікація» з публічною адресою Vertep і каналом Telegram; у вікні job кнопка «Редагувати» враховує права.
- Секрети: сховище перенесено в PostgreSQL, файл видаляється після перевірки; вузли отримують секрети через CORE лише для каналу поточної задачі.
- Безпека: токен бота Telegram маскується в текстах помилок.
- Реліз позначено `rollback_safe=false`, щоб відкат повертав сховище секретів разом із БД.
- `AGENTS.md`: уточнено правила для нових функцій, команди `пуш` і зберігання секретів.

## ПРАВИЛЬНА НАЗВА: 0.0.3.35
- Worker: після 404/409 результату чи renew задача скасовується, heartbeat і claim тривають.
- Scheduler: `_job_is_due` не блокує event loop; збій scheduler не зупиняє job; одна постановка job у пул; `SCRIPTING` відновлюється після рестарту.
- Job: завдання `video` без workflow завершується зрозумілою помилкою; застаріле посилання не відтворює видалений job.
- Оновлення: watchdog і startup recovery беруть compose активного релізу; `NORMAL` після rollback лише після перевірки здоров'я; перервані `RESTARTING` і `VERIFYING` відкочуються; startup recovery враховує стан у PostgreSQL.
- Web: 5xx сесії не веде на login; policy оновлюється таймером; дії job враховують policy; помилка дає одне повідомлення; прогрес оновлення опитується; дії canary мають підтвердження.
- Персонажі: блок референсів у вікні створення й редагування на сторінці `/characters`.
- Publisher: mock працює лише в demo-режимі; CORE поза demo відхиляє mock-receipt; TikTok і Threads не подають синтетичний URL.
- Telegram: статус показує фактичні вузли й jobs; dispatcher перевіряється через `/health`; `send_message` без токена позначається як недоставлене.
- Звіт #122 узгоджено з рішенням #321; із блоку `core` у compose прибрано застарілі `BACKUP_*_CMD`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.34
- CI: MoneyPrinter розділено на завдання `moneyprinter-pinned-image`, `-media`, `-lifecycle` і підсумковий `moneyprinter-pinned-runtime`; усі докази одного SHA використовують один образ.
- CI: тести rollout винесено з `fleet-persistence-runtime-acceptance` у паралельне завдання `fleet-rollout-acceptance`, його артефакт входить у звіт критеріїв.
- Тести: у lifecycle опитування worker скорочено до 2 с, тайм-аут рендеру в тесті перевищення становить 120 с замість 600 с, тайм-аут rollout workers-first становить 120 с замість 180 с.
- Worker і VideoEngine: додано налаштування `WORKER_POLL_INTERVAL_SECONDS` і `VERTEP_VIDEO_ENGINE_TIMEOUT_SECONDS`; типові значення 15 с і 600 с не змінено.
- Тести Lab: `test_web_compose_is_self_contained_and_isolated` враховує сервіс `lab-executor`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.33
- Lab: встановлення однією командою `bootstrap-lab.sh` на окремій Ubuntu 24.04 VM; панель доступна лише локально, спільний GPU вимкнено.
- Спільний GPU: у CORE додано `/lab-lease/v1` для видачі, відкликання й звільнення дозволу; за замовчуванням вимкнено, завдання Vertep мають пріоритет.
- Lab викликає модель через `/lab-lease/v1/inference` лише з чинним дозволом; відкликання перериває виклик, а при звільненні модель прибирається з пам'яті.
- Lab: додано `lab/role_service.py` для завдань аудиту, перевірки та звіту й підтримку власного сертифіката Vertep.
- На реальній VM і GPU не перевірено.

## ПРАВИЛЬНА НАЗВА: 0.0.3.32
- Тести: перевірка зібраного GPU-образу в `tests/test_gpu_built_inventory.py` звіряє також коміт вузла `ComfyUI_IPAdapter_plus`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.31
- Референси персонажа: у редакторі можна прикріпити до 5 зображень PNG, JPEG або WebP; вони автоматично застосовуються в генерації зображень цього персонажа. Вузол отримує файли з CORE і перевіряє контрольну суму.
- ComfyUI: шаблон `workflows/image/ip-adapter.json`, розширення ComfyUI_IPAdapter_plus із закріпленою версією в образах NVIDIA й AMD. Шаблон без входу `{{REFERENCE_IMAGE}}` завершує генерацію з референсами помилкою. Моделі IP-Adapter додаються на сервер окремо; реальна генерація не перевірялась.
- Тести: браузерний тест майстра враховує крок Telegram; тест запиту оновлення очікує фактичну версію.

## ПРАВИЛЬНА НАЗВА: 0.0.3.30
- Web UI: фонова перевірка вікна налаштування більше не розлогінює й не показує помилку; це усуває збій Browser E2E версії 0.0.3.29.
- Оновлення: адмінка показує фактичну версію, а не версію останньої спроби; тимчасова помилка 5xx під час дренажу більше не зупиняє оновлення.
- Черга: видалення Job прибирає його задачі, а після перезапуску CORE прибираються задачі раніше видалених Job.
- Сертифікат: новий самопідписаний сертифікат містить адресу, з якої зайшов адміністратор; bootstrap записує IP-адресу як IP; у Налаштування → Безпека можна завантажити сертифікат.
- Ролі: додаткові ролі оцінюються за контейнерами цього вузла; контейнери невибраних ролей не погіршують стан `core`; невибрані ролі показані як «Не вибрано».

## ПРАВИЛЬНА НАЗВА: 0.0.3.29
- Telegram: порожній список чатів більше нікого не пускає; `/retry`, `/cancel`, `/approve`, `/publish` лише для адміністратора; кнопки перевіряють чат; webhook вимагає секрет; некоректне оновлення не блокує наступні.
- Backup: `backup-service` отримав пароль бази й адресу CORE; Redis копіюється та відновлюється поключово; `backup.key` не входить у копію; перед відновленням створюється копія поточних даних; tmpfs 512 МБ, дампи на диску, копія понад 512 МБ розбивається на файли.
- Оновлення: `vertep update` показує перебіг до результату; `GET update/readiness` лише читає, дренаж виконує `POST /api/system/update/drain`; watchdog не перезапускає сервіси через невдале оновлення й під час оновлення; кнопка «Оновити» потребує підтвердження й прав.
- Оновлення старих установок записує `DEMO_MODE=false`; `REQUIRE_UPDATE_KEY_LIFECYCLE=true` вмикається під час встановлення й оновлення.
- Web UI: вікно завершення налаштування після оновлення; майстер отримав кроки Telegram і ключа резервних копій; перемикач «Статичний / Динамічний workflow» (типовий статичний) і значки пояснень біля перемикачів.
- Динамічний workflow: шаблон `deploy/workflow-definitions/standard.yaml`, передача результатів між кроками `worker/workflow_inputs.py`; встановлення його не вмикає, реальний сервер не перевірявся.
- Черга: задача видаленого Job більше не ламає `claim_task`. Worker надсилає `scheduler_tags`. Voice: вузол без каталогу голосів не вважається готовим.
- `AGENTS.md`: Issue з перенесеним залишком закривається як `not_planned`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.28
- Встановлення: `bootstrap.sh` записує `DEMO_MODE=false`, тому нова установка виконує реальну генерацію замість заглушок. Наявні установки отримають це після повторного запуску bootstrap або ручної зміни `.env`.
- Тести: `tests/test_dispatcher_service_contract.py` оновлює `last_seen` під час виконання; раніше у повному наборі вузол вважався застарілим і CI падав. `tests/test_bootstrap_wizard.py` перевіряє вимкнення демо-режиму.

## ПРАВИЛЬНА НАЗВА: 0.0.3.27
- Dispatcher: сервіс вибору worker приймає й застосовує `task_type`, `min_vram_mb`, `voice_requirements`; у штатній конфігурації з `DISPATCHER_URL` спеціалізовані вузли знову отримують свої задачі, а непридатні не обираються.
- `deploy/docker-compose.yml`: контейнер `dispatcher` отримав `REQUIRE_WORKER_SELF_TEST=true`, тому вузол без чинного self-test не обирається.
- Тести: `tests/test_dispatcher_service_contract.py` порівнює вибір із сервісом і без нього та перевіряє налаштування compose.
- `.gitignore`: локальний файл аудиту `audit-0311-closed-issues.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.26
- Оновлення: перехід зі старого layout, перерваний між `prepare` і `activate`, більше не блокує повтор і не веде систему в EMERGENCY — `scripts/vertep` прибирає недоактивоване дерево перед повторною підготовкою.
- Звіт критерію 390: блок `source_403` зв'язує R1–R3 #403 із джерелом, тестами, expected/actual, маршрутом, трасою і JUnit; `pinned_runtime` містить digest образу, upstream, config і SHA; R3 має PASS лише на маршруті `pinned-proxy`.
- Звіт `issue-122-acceptance-report.py`: M3 враховує всі 13 сценаріїв збоїв навколо pinned-рантайму, зокрема cancel у черзі, cancel під час виконання і перерване завантаження.

## ПРАВИЛЬНА НАЗВА: 0.0.3.25
- Web UI, панель: стан вузлів, системи та job одразу з'являється на екрані; раніше панель могла показувати «Немає підключених вузлів», хоча вузли працюють (`dashboard.component.ts`).
- Тести MPT: кожен тест має власний `job_id` і submit key, бо спільний pinned-рантайм зберігає ключі між тестами; сценарії зі збоями пройшли через проксі перед реальним рантаймом.
- Стабілізовано `test_text_redis_process.py` (узгодженість трьох окремих читань черги) і `test_restart_effect_survives_a_core_process_restart` (обрив з'єднання при навмисному аварійному завершенні CORE).

## ПРАВИЛЬНА НАЗВА: 0.0.3.24
- Bootstrap: резервне копіювання більше не обривається мовчки на `tar: file changed as we read it`, коли CORE дописує файли встановленої системи; код 2 і вище від `tar` завершує bootstrap зрозумілою помилкою.
- `vertep apply-update`: архівація живих каталогів через `archive_live` терпить змінені файли, а реальний збій виявляє через `gzip -t`.
- Runtime bundle: `build-runtime-bundle.py` зберігає виконуваний біт, щоб `scripts/vertep` у bundle не мав режиму `0644`.
- Тести й CI (#403): Telegram-відновлення до термінального успіху, відмова пошкодженого архіву в браузері, читання pinned-виводу MoneyPrinterTurbo через оновлення та rollback CORE, контрольовані збої навколо pinned runtime; звіти `issue-122-acceptance-report.py` і `report_criterion_390.py` враховують ці сценарії та їхній маршрут.

## ПРАВИЛЬНА НАЗВА: 0.0.3.23
- Тести: `drain_executor` у `tests/media_harness.py` чекає завершення всіх потоків CORE executor, а не лише вільного; усунено нестабільність `test_cancel_during_render_discards_the_result`, через яку падав `media-acceptance`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.22
- Bootstrap: `curl … | bash` більше не зупиняється мовчки після кроку «Backing up the installed system» — скрипт загорнуто в один блок, тож bash прочитує його повністю до виконання, і `docker compose exec` під час резервного копіювання не забирає решту скрипта зі stdin; додано тест `tests/test_bootstrap_stdin.py`.
- Web UI, розділ «Оновлення»: кнопки «Підтвердити canary» і «Відкотити canary» показуються лише коли поетапне оновлення очікує підтвердження, «Скасувати поетапне оновлення» — лише для активного поетапного оновлення.
- Звіт `issue-122-acceptance-report.py`: M4 отримує PASS лише тоді, коли пройшли й сценарії cleanup та duplicate-key (#402), з маршрутом і трасою кожного.

## ПРАВИЛЬНА НАЗВА: 0.0.3.21
- Тести #402 M3 на процесному маршруті (stand-in): справжній timeout рендера 600 с із повтором за тим самим submit key, перезапуск вузла до voice staging, cancel при недосяжному runtime.
- Звіт `issue-122-acceptance-report.py`: M3 отримує PASS лише за умови, що пройшли всі процесні сценарії, а не тільки 28 pinned assertions; для кожного сценарію — expected/actual, маршрут і траса з JUnit (task ID і кількість відправок в upstream, submit key, версії та хеші).
- Звіт критерію 390: тести з позначкою «не доказ» видимі з причиною, але не блокують критерій; кожен рядок має `expected` і файл JUnit, звіт — посилання на CI run.
- Виправлено тест моніторингу в браузері після перекладу станів алертів («Стан: вирішене»); Browser-тест Update Center на стандартному consumer коректно пропускається без bash/Docker.

## ПРАВИЛЬНА НАЗВА: 0.0.3.20
- Оновлення: інсталяцію CORE зі старим пласким layout, яка вже рендерила відео, знову можна оновити — `release-layout.py` не враховує дані інсталяції (`storage`, `config`, `logs` тощо) у digest і не копіює їх у реліз; rollback до першої активації більше не падає через відсутній `.activation.json`.
- Тести #401: Update Browser через стандартний consumer (збій, rollback, повтор), Browser restore через реальні CORE і Backup Service, читання застосунком після restore, workers-first rollout із timeout CORE, Native-рендер, який CORE читає після update/rollback/recreate, а також versions/approvals/квитанції/хеші/mapping для Native і MPT після recreate і restore.
- Тести #402: перезапуск вузла до і після task ID, відсікання дубльованого результату, обмежені повтори при 429/5xx і malformed-статусі на процесному маршруті.
- CI: fleet-job збирає web-v2 і запускає Browser-тести; звіт критерію 390 враховує JUnit MPT-job; відкритих підпунктів у звіті не лишилося.

## ПРАВИЛЬНА НАЗВА: 0.0.3.19
- Імпорт MP4: перевірка фактичної тривалості через `content_duration`; обрізане відео відхиляється як `upstream_result_corrupted`.
- Оновлення: `release-layout.py discard` прибирає залишки невдалого релізу перед повтором, тож retry більше не ескалює в EMERGENCY.
- CORE watchdog викликає `advance_rollout()`, rollout з вузлом offline більше не зависає.
- `UpdateLease`: втрата БД під час unlock не маскує результат; recovery бере lease до переходу в RECOVERING; фінальний результат пишеться в журнал (OUTCOME).
- Нові тести #401/#402: Docker-тести fleet (rollback+retry, canary, offline, втрата lease DB, Telegram-фази), читання Job застосунком після update/rollback/retry/recreate, MPT-процесні сценарії; звіт критерію 390 з відкритими підпунктами та CI job `criterion-390-report`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.18
- Web UI: статуси ролей (`READY`/`DEGRADED`/`OFFLINE`/`UNKNOWN`), стан і фаза оновлення, поетапне оновлення, тип і стан сповіщень показуються українською; спільні словники `runtimeStatusLabel`, `updateStateLabel`, `systemStateLabel` у `web-v2/src/app/core/presentation.ts`; у розділі «Безпека» — «У нормі», «не налаштовано», «робочий режим».
- `core/api/observability.py`, `core/first_run.py`: рекомендації перевірки безпеки, опис стану сховища секретів і повідомлення сповіщень формуються українською.
- `scripts/apply-deployment.py`: помилки розгортання ролі українською (зокрема «Немає підтвердження міграції: сервіс 'migrate' не запускався»).
- `Dockerfile`: образ CORE містить `scripts/qualify_infrastructure.py` — без нього `/api/real-tests/scenarios` повертав 500; новий тест `test_core_image_ships_every_script_module_the_runtime_imports` перевіряє, що кожен `scripts.*`, який імпортує рантайм, є в образі.
- Тести оновлено під українські тексти.

## ПРАВИЛЬНА НАЗВА: 0.0.3.17
- `AGENTS.md`: команда `пуш` створює commit з `[skip ci]` у тілі повідомлення (назва — лише версія), тому CI та Browser E2E після неї не запускаються; `тест` публікує без `[skip ci]` і запускає їх; `реліз` для commit від `пуш` спершу запускає CI та Browser E2E для того ж SHA через `workflow_dispatch`.
- `.github/workflows/ci.yml`: додано `workflow_dispatch`.
- `.github/workflows/release.yml`: `prepare` не запускає Docker-тести штатного consumer (`test_standard_host_consumer_docker.py`, `test_standard_core_consumer_docker.py`) — вони обов'язкові в CI для того ж SHA, а повторний запуск у release обривав runner (Release 0.0.3.15 #185 скасовано на кроці тестів).
- **#397 M3**: процесний тест `test_a_node_killed_mid_render_loses_its_lease_and_another_node_finishes_the_attempt` — вузол убито посеред рендера, lease спливає, спробу перепризначено іншому вузлу з тим самим submit key, upstream task один, імпортовано результат нового власника; `issue-122-acceptance-report.py` враховує цей випадок у рядку M3. У `tests/conftest.py` зареєстровано маркери `stand_in` і `lease_seconds`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.16
- `AGENTS.md`: три команди публікації замість двох — `пуш` (версійні файли, `compileall`, `git diff --check`, commit, push у `main`; повні тести виконує CI після push), `тест` (колишній `пуш`: додатково повний локальний `pytest` перед commit) і `реліз` (без змін, спирається на `тест`); оновлено §0.1, §0.4, §2.1, §2.6, §2.6.1, §2.9, §2.10, §2.18, §2.19 і розділ 4.

## ПРАВИЛЬНА НАЗВА: 0.0.3.15
- `tests/test_standard_host_consumer_docker.py`: прибрано `test_canary_promotion_flow_with_standard_consumer` — він викликав покрокову машину станів `reconcile_rollout` один раз у процесі тесту над state-файлом, не пов'язаним із CORE, тож `AWAITING_PROMOTION` був недосяжний; логіку canary доводить `tests/test_rolling_update.py`, процесний canary лишається відкритим (#396 F1).
- `.github/workflows/ci.yml`: тести зі скасуванням активного apply (`interruption`, `retry_does_not_return_deleted_seeds`, `cancel_during_an_active...`) винесено з `fleet-persistence-runtime-acceptance` в окремий job `fleet-cancel-path-acceptance` з аудитом ядра на `kill`/`tkill`/`tgkill`, що транслюється в лог у реальному часі — на цьому шляху обривався runner.
- `scripts/report_criterion_390.py`: прибрано рядок видаленого тесту.

## ПРАВИЛЬНА НАЗВА: 0.0.3.14
- `tests/test_standard_host_consumer_docker.py`: canary-тест фіксує попередній екземпляр вузла до оновлення, а не після нього; повторний реліз у recovery-тесті збирається у власному каталозі; прибрано `test_db_loss_during_active_apply_blocks_mutation_and_correlates_result` — `chmod` каталогу стану не моделює втрату БД, блокував сам lease і залишав нечитабельний каталог, що зривав завантаження evidence.
- `scripts/report_criterion_390.py`: прибрано рядок видаленого тесту.
- `.github/workflows/ci.yml`: `local-contracts` не запускає Docker-тести штатного consumer повторно — вони обов'язкові у `fleet-persistence-runtime-acceptance`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.13
- `tests/test_standard_host_consumer_docker.py`: прибрано `test_active_process_overlap_recovery_does_not_duplicate_work` (з 0.0.3.7) — він дублював наявний cancel-тест, за аудитом #396 не був доказом, і на ньому щоразу обривався runner у fleet та `local-contracts`; CORE fixture отримав `RATE_LIMIT_PER_MINUTE`, бо опитування з однієї адреси давало `429`.
- `scripts/report_criterion_390.py`: прибрано рядок видаленого тесту.

## ПРАВИЛЬНА НАЗВА: 0.0.3.12
- `tests/test_mpt_process_lifecycle.py`: процесний доказ M2 виконується лише в pinned job (або з `VERTEP_MPT_PROCESS_LIFECYCLE=1`); у загальному наборі на stand-in він зависав і зривав `local-contracts`. На pinned runtime 0.0.3.11 обидва процесні тести пройшли.
- `tests/test_standard_host_consumer_docker.py`: drain-тест читає рішення drain з `update_state.desired_state`, як його публікує `/api/workers`.
- `.github/workflows/ci.yml`: fleet job фоново записує використання пам'яті й диска кожні 15 с, щоб причина обриву runner лишалась у лозі.

## ПРАВИЛЬНА НАЗВА: 0.0.3.11
- **#397 M2**: новий `tests/test_mpt_process_lifecycle.py` — окремі процеси CORE (`uvicorn core.app:app`) і штатний `python -m worker.service`: CORE лише відправляє assembly-спробу, вузол забирає її, рендерить через `MoneyPrinterEngine` у власному root, CORE перевіряє hash та імпортує; дві ревізії з незмінною історією, відмова застарілого/повторного схвалення, Native regression без вузла. Тест додано до pinned job CI.
- **#397 M5**: `issue-122-acceptance-report.py` оцінює M2 за `process-lifecycle-pinned.xml` (PASS лише коли обидва процесні тести виконані на pinned-маршруті, інакше NOT_RUN/FAIL) і хешує цей артефакт.
- **#396 P5**: `report_criterion_390.py` не зараховує JUnit іншого SHA (`--run-sha`/`GITHUB_SHA`), записує sha256 JUnit і позначає `offline_target`/`active_process_overlap` як NOT_PROOF; звіт будується в fleet job з JUnit цього ж прогону.
- **#396 F1**: drain-тест виконує справжню спробу admission вузла в стані DRAINING (`POST /api/tasks/claim` → `task: null`); прибрано штучний `UPDATE_TIMEOUT_SECONDS=5`, після якого fleet job обривався.
- `.github/workflows/ci.yml`: fleet job звільняє диск перед тестами, показує `df`/`docker system df` після них і запускає pytest з `-v`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.10
- `tests/test_standard_host_consumer_docker.py`: тести, додані в 0.0.3.7, використовували недопустимі `request_id` (`"g" * 32` тощо) і падали на «Invalid update request» ще до суті — замінено на hex-ідентифікатори; drain-тест використовує справжній `POST /api/nodes/{id}/actions` (drain → update → resume); прибрано `test_caller_refusal_propagates_without_mutation`, що вимагав відмови для штатного update без `target_version`.
- `tests/test_standard_core_consumer_docker.py`: скасовано запуск CORE з UID/GID хоста з 0.0.3.8, через який CORE не ставав healthy; читання `config/` для бекапу штатним consumer забезпечує `chmod a+rX` у disposable-контейнері.
- `tests/test_mpt_media_matrix.py`: тест повторного призначення lease перевіряє відповідь runtime (`reconciled` і той самий `task_id`), а не кількість POST, які wrapper відповідає з durable-запису.
- `.github/workflows/ci.yml`: `local-contracts` отримав `timeout-minutes: 45`, бо набір виконує також Docker-тести штатного consumer.

## ПРАВИЛЬНА НАЗВА: 0.0.3.9
- `scripts/moneyprinter-recovery-check.py`: після падіння wrapper у вікні acceptance→staging перевірка чекає, поки upstream асинхронно створить каталог саме цього task, і вимагає рівно один новий task.
- `.github/workflows/ci.yml` (`ubuntu-bootstrap-lifecycle`): запити `curl` у bootstrap отримують read-only токен job через `CURL_HOME`, щоб спільний ліміт GitHub API (`403`) не зривав інсталяцію; `qualify_ubuntu_bootstrap.py` не падає зі зворотним трасуванням, якщо Docker ще не встановлено.
- `tests/conftest.py`: при `VERTEP_STREAM_FAILURES=1` трейсбек кожного падіння друкується одразу; увімкнено для `local-contracts` і `fleet-persistence-runtime-acceptance` разом із `faulthandler_timeout=600`, щоб скасований чи завислий job показував причину.

## ПРАВИЛЬНА НАЗВА: 0.0.3.8
- Видалено `debug_test.py`, випадково закомічений у 0.0.3.7: він ламав збирання тестів у `local-contracts` (Windows-шлях на Linux).
- **#395 M3**: виправлено fencing assembly-спроби в `core/api/tasks.py` — після закінчення lease і передачі task іншому вузлу попередній власник втрачає ownership, тож його запізнілий renew/результат відхиляється (`409`); додано тест повторного призначення з тим самим `submit_key`.
- **#395 M4**: `moneyprinter-recovery-check.py` доводить рестарт у вікні acceptance→staging справжнім падінням окремого процесу wrapper, а не переписуванням стану; виправлено fake у `tests/test_moneyprinter_recovery_check.py`.
- `tests/test_mpt_media_matrix.py`: тест lease перевіряє відсутність повторного upstream submit; прибрано два тести, що не перевіряли процеси чи рестарт.
- **#394 B2/B3/B4**: executor-тести update agent для expiry, channel, compatibility, downgrade, cross-origin, revoke, rotation, unsafe archive і symlink; рядки матриці мають тип доказу (`executor-entry`/`component`); `qualify_ubuntu_bootstrap.py` переводить свіжу інсталяцію в immutable layout перед перевіркою failure→rollback.
- **#393 P5**: `report_criterion_390.py` бере статуси з JUnit замість захардкодженого PASS і позначає тести, що не доводять критерій; прибрано 5 фіктивних тестів із `test_standard_host_consumer_docker.py`.
- `tests/test_standard_core_consumer_docker.py`: CORE-контейнер запускається з UID/GID хоста, щоб бекап `config/` штатним consumer не падав з `Permission denied`; прибрано дубльовану вставку `ci_data`.

## ПРАВИЛЬНА НАЗВА: 0.0.3.7
- Harness-и #391–#393: `qualify_ubuntu_bootstrap.py` (маршрут failure→rollback), `qualify_bootstrap_lifecycle.py` (рядки B4 за точними test ID), `moneyprinter-recovery-check.py` (lost response, busy 409, вікно acceptance→staging).
- Додано `report_criterion_390.py`, `report_criterion_392.py` та нові тести в `test_standard_host_consumer_docker.py` і `test_mpt_media_matrix.py`.
- Помилково додано налагоджувальний `debug_test.py` (видалено в 0.0.3.8); `VERSION` не оновлено.

## ПРАВИЛЬНА НАЗВА: 0.0.3.6
- **#390 F1/F2 (CORE role)**: додано `tests/test_standard_core_consumer_docker.py` — штатний `scripts/vertep` оновлює CORE-роль із PostgreSQL/Redis, міграціями й backfills; збій міграції повертає `ROLLED_BACK`, корельований із запитом, з відновленням БД із дампу.
- `.github/workflows/ci.yml`: тест CORE-ролі підключено до job `fleet-persistence-runtime-acceptance`.
- `tests/test_mpt_recovery.py`: виправлено регресію 0.0.3.5 — `test_runtime_without_voice_staging_is_refused` використовує реальний HTTP runtime без voice staging замість видаленого параметра.

## ПРАВИЛЬНА НАЗВА: 0.0.3.5
- **#391 B2**: додано тести executor trust boundary для unsafe archive, symlink, cross-origin атак (`test_safe_extract_rejects_symlink_member`, `test_safe_extract_rejects_path_traversal_member`, `test_safe_extract_rejects_absolute_path_member`, `test_safe_extract_rejects_cross_origin_hardlink`, `test_safe_extract_rejects_size_bomb`, `test_safe_extract_accepts_legitimate_archive`) у `tests/test_update_security.py`.
- **#391 B3**: додано `simulate_bootstrap_failure_and_rollback()` у `scripts/qualify_ubuntu_bootstrap.py` — перевірка failure→rollback маршруту після activation: rollback executor викликається, система залишається healthy, credentials та certificate збережені.
- **#391 B4**: додано `EXECUTOR_TRUST_DIMENSIONS` та `b4_dimension_report()` у `scripts/qualify_bootstrap_lifecycle.py` — criterion-level report із test IDs, observed executor architecture, harness SHA, NOT_RUN/PARTIAL/PASS статусом per dimension (tamper, expiry, revoke, channel, downgrade, rotation, recovery, unsafe_archive, symlink, cross_origin, compatibility).
- `scripts/qualify_bootstrap_lifecycle.py`: `criteria()` тепер розраховує B4=PASS коли B2=PASS, B4=PARTIAL коли частковий, B4=FAIL інакше; `trust_dimensions` список додано до звіту.
- `tests/test_standard_host_consumer_docker.py`, `tests/test_backup_process_acceptance.py`, `scripts/issue-122-acceptance-report.py`, `scripts/moneyprinter-runtime-check.py`, `.github/workflows/ci.yml`, `tests/test_mpt_media_matrix.py`: незакомічені зміни від попередніх задач включено до цього коміту.

## ПРАВИЛЬНА НАЗВА: 0.0.3.4
- `scripts/update-agent.py`: покращено `_terminate_process` для контейнерів — використання `kill -SIG -pgid` та `pkill -g pgid` для надійного вбивання цілої групи процесів; очікування завершення всіх процесів групи, а не лише батьківського; виправляє тест `test_run_fenced_kills_child_processes_of_apply` на arm64 (Issue #388 B2/B4).

## ПРАВИЛЬНА НАЗВА: 0.0.3.3
- `scripts/update-agent.py`: виправлено `_terminate_process` для надійного вбивання всього дерева процесів на arm64 контейнерах; додано fallback через `/proc` для рекурсивного вбивання дочірніх процесів, якщо `os.killpg` не спрацював (PermissionError), що виправляє тест `test_run_fenced_kills_child_processes_of_apply` (Issue #388 B2/B4).

## ПРАВИЛЬНА НАЗВА: 0.0.3.2
- `bootstrap.sh`: виправлено встановлення AMD ROCm — перевірка наявності `/dev/kfd` та `/dev/dri` перед спробою встановлення; на CI runners без AMD GPU установка пропускається, що усуває помилку "E: Unable to correct problems, you have held broken packages" (Issue #388 B3).

## ПРАВИЛЬНА НАЗВА: 0.0.3.1
- `core/api/job_helpers.py`: виправлено lint помилки (F401: прибрано невикористані імпорти `VideoVersion`, `build_script_prompt`; F841: прибрано невикористані змінні `identity`, `error`, `record`, `queued`, `worker_name`; F821: виправлено помилку `release_assembly_release` → `release_assembly_hold`; F541: виправлено f-string без плейсхолдерів; E127: виправлено over-indented continuation lines; додано відсутній імпорт `_progress` з `..pipeline`).
- `core/api/tasks.py`: виправлено E131 continuation line alignment у функції `queue_tasks()`.
- `tests/test_mpt_media_matrix.py`: виправлено `test_the_runtime_is_never_asked_to_generate_or_publish` для динамічного вилучення `task_id` з реальних запитів (підтримка UUID від справжнього pinned runtime).

## ПРАВИЛЬНА НАЗВА: 0.0.3.0
- `scripts/vertep`: під час оновлення CORE backfills виконуються через compose-сервіс `migrate` з образу нового релізу; раніше `migrate.py` запускався в старому контейнері `core` за шляхом хоста, якого там немає, тож штатне оновлення CORE через update-agent мало падати з «PostgreSQL backfills failed» (#387 F1/F2).
- `tests/test_standard_host_consumer_docker.py`: справжній Backup Service знімає дані, штатний consumer оновлює Worker, дані відновлюються, а контейнер Worker читає відновлені схвалення, квитанції й відповідності після оновлення, рестарту і rollback (#387 P4).
- `scripts/qualify_ubuntu_bootstrap.py`, `tests/test_qualify_ubuntu_bootstrap.py`, CI-job `ubuntu-bootstrap-lifecycle`: справжній `bootstrap.sh` на Ubuntu 24.04, TLS-handshake з точним сертифікатом, `/api/health` по HTTPS, оновлення сертифіката з перезавантаженням proxy і повторний bootstrap зі збереженням даних, облікових даних і сертифіката (#388 B3).
- `scripts/moneyprinter-recovery-check.py`: на справжньому pinned runtime перевіряються відмова відсутнього голосу до POST без «відновлення» через пізнє staging, повтор після повторного staging без втрати вхідних даних, скасування за ключем без видачі задачі, що виконується, за зупинену; режими `--serve`/`--stop` для pytest проти контейнера (#389 M3/M4).
- `tests/test_mpt_media_matrix.py`: з `VERTEP_MPT_PINNED_URL` ті самі тести медіаматриці проходять через справжній pinned submit/status/download; fault-injection stand-in у цьому режимі позначаються як непридатні; CI-job `moneyprinter-pinned-runtime` запускає матрицю проти контейнера з JUnit (#389 M1).
- `tests/test_text_redis_process.py`: одноразовий CORE процесного тесту має підвищений rate limit, бо опитування кожні 0,1 с перевищувало production-ліміт 300/хв і давало нестабільний HTTP 429.
- `tests/test_local_contracts.py`, `tests/test_moneyprinter_recovery_check.py`: контракт виклику backfills і логіка нових перевірок відновлення.

## ПРАВИЛЬНА НАЗВА: 0.0.2.99
- `.github/workflows/release.yml`: draft GitHub Release створюється через API, а його `id` береться з відповіді, а не зі списку релізів (список оновлюється із затримкою, через що реліз 0.0.2.97 впав з «Draft release … was not created»); перед створенням перевіряється наявність tag, артефакти завантажуються прямо в draft.
- `tests/test_standard_host_consumer_docker.py`: тестовий маніфест містить образ GPU-сервісу `comfyui`, якого вимагає `update-runtime-env.py`; при невдачі тест виводить повне повідомлення й лог update-agent та стан контейнерів; сценарій невдалого перенесення legacy-інсталяції перевіряє, що відмова сталася саме через symlink (#387).
- `scripts/qualify_bootstrap_lifecycle.py`: хостовий Docker-тест виконується до контейнерного, бо root-контейнер створював у checkout файли (`logs/core.jsonl`), недоступні непривілейованому процесу (#388 B2).
- `scripts/moneyprinter-recovery-check.py`, `tests/test_moneyprinter_recovery_check.py`: на справжньому pinned MPT-контейнері перевіряються idempotency `submit_key`, відновлення відповідності ключа після рестарту контейнера, відмова підробленого голосу до POST і `unknown` для невідомого ключа; кількість upstream-задач рахується в pinned-сховищі (#389 M3/M4).
- `.github/workflows/ci.yml`: job `moneyprinter-pinned-runtime` зберігає зібраний образ і запускає перевірку відновлення (таймаут 60 хв); `tests/test_release.py` оновлено під новий спосіб створення релізу.

## ПРАВИЛЬНА НАЗВА: 0.0.2.98
- `tests/conftest.py`: фікстура `signed_update_server` — справжній HTTPS-сервер оновлень з RSA-підписаними маніфестами; update-agent сам перевіряє підпис, sha256 і replay (#387 F1).
- `tests/test_core_rollout_coordinator.py`: сценарії rollout більше не підміняють `validate_manifest`/replay; додано перевірку, що підроблений маніфест відхиляється до будь-якої мутації й не перезапускає runtime (#387 F1/F2).
- `tests/test_standard_host_consumer_docker.py`: штатний `scripts/vertep` з update-agent проводить Worker у Docker через update (з переходом зі старої плоскої інсталяції), restart і rollback; перевіряються заміна контейнера, версія й образ з самого контейнера, кореляція з операцією, хеш даних споживача; підроблений реліз і невдале перенесення legacy-інсталяції не чіпають контейнер (#387 F1/P1).
- `tests/test_update_operation_lifecycle.py`: Telegram-операція оновлення проходить помилку, повтор і успіх на справжньому маршруті executor; звірку і сповіщення робить окремий перезапущений процес CORE (#387 F3).
- `tests/test_update_browser_e2e.py`: Update Browser працює зі справжнім підписаним каналом, перевіряє повтор після відкату і показ результату після рестарту процесу CORE (#387 F3).
- `tests/test_backup_process_acceptance.py`: відмови відновлення через CORE для чужого snapshot/файлу та часткового архіву, повтор з тим самим токеном, невдала віддалена копія без успішного receipt (#387 P3).
- `scripts/qualify_bootstrap_lifecycle.py`, `tests/test_qualify_bootstrap_lifecycle.py`: матриця довіри executor виконується всередині контейнера `linux/<arch>`, у звіт записується архітектура процесу, що виконує тести; B2 PASS лише без пропусків (#388 B2).
- `.github/workflows/ci.yml`: Docker-тести штатного consumer обов'язкові в `fleet-persistence-runtime-acceptance`; job `bootstrap-lifecycle-acceptance` має таймаут 60 хв і вивантажує докази з контейнера.

## ПРАВИЛЬНА НАЗВА: 0.0.2.97
- `bootstrap.sh`: повторний запуск на встановленій системі з release layout робить знімок (конфігурація, `.env`, дамп PostgreSQL, `SHA256SUMS`), активує нову версію так само, як `vertep apply-update`, і при помилці після активації автоматично виконує `vertep rollback`.
- `bootstrap.sh`: відмовляє в downgrade встановленої системи на старіший реліз (обхід лише через `VERTEP_ALLOW_DOWNGRADE=1`); перевірка доступності та визначення релізу виконуються одним запитом до GitHub API з повторними спробами.
- `core/update_protocol.py`: HTTP 403/429 від сервера оновлень (ліміт GitHub API) більше не повторюється марно, а повідомляється з часом скидання ліміту; помилка replay підказує аудитований спосіб скидання.
- `scripts/update-agent.py`: пакет завантажується й перевіряється до переходу в maintenance/drain; додано аудитовану операторську команду `--reset-replay-state --reason`.
- `.github/workflows/release.yml`: Release створюється як draft і публікується лише після перевірки всіх артефактів; теги `:latest` образів переносяться тільки після публікації; маніфест оновлення перевіряється з прапорцями appliance від попередньої версії.
- `.github/workflows/release-expiry.yml`: щотижнева перевірка строку дії підписаного маніфесту останнього релізу (помилка, якщо лишилося менше 60 днів).
- `scripts/build-runtime-bundle.py`, `scripts/runtime-contract.py`, `db/README.md`: `database_schema` визначається з найбільшого номера міграції в `db/`, стратегію можна оголосити в `db/compatibility.json`; строк дії маніфесту задається `RUNTIME_MANIFEST_VALIDITY_DAYS` (30–730, типово 365).
- `scripts/release.py`: run_id release workflow визначається як новий запуск після dispatch, таймаут workflow повідомляється явно; публічні `.pem` дозволено, приватні ключі будь-якого типу блокуються.
- `.gitignore`: ігноруються `fastagent.secrets.yaml`.
- `tests/test_release_hardening.py`, `tests/test_release_contract.py`: регресійні тести для наведених змін; заголовки ключів у тесті сканера секретів складаються під час виконання, тому сам файл не спрацьовує на перевірку секретів.

## ПРАВИЛЬНА НАЗВА: 0.0.2.96
- `docker/backup/Dockerfile`: в образ `backup-service` додано `psutil==7.0.0`; без нього сервіс падав під час старту (`ModuleNotFoundError: No module named 'psutil'` у `recover_interrupted_restore`) і перезапускався по колу після встановлення 0.0.2.94.
- `docker/publisher/Dockerfile`: в образ `publisher` копіюються `core/__init__.py` і `core/logging_config.py`, бо збереження квитанції публікації імпортує `core.logging_config.redact_payload`.
- `tests/test_service_image_dependencies.py`: новий тест перевіряє, що образи tts/publisher/backup встановлюють або копіюють кожен модуль, який імпортує їхній сервіс, включно з імпортами всередині функцій.

## ПРАВИЛЬНА НАЗВА: 0.0.2.95
- `bootstrap.sh`: перевірка фактичної версії Docker Compose відкидає суфікс Ubuntu-пакета (`2.40.3+ds1-0ubuntu1~24.04.1` → `2.40.3`), тому bootstrap більше не зупиняється з хибною помилкою «Docker Compose runtime version mismatch»; точний pin пакета й надалі перевіряється через `dpkg-query`.
- `tests/test_bootstrap_wizard.py`: додано перевірки, що Ubuntu-суфікс закріпленої версії приймається, а інша версія з таким суфіксом відхиляється.

## ПРАВИЛЬНА НАЗВА: 0.0.2.94
- `scripts/issue-122-acceptance-report.py`: створення `MoneyPrinterEngine` у перевірці можливостей середовища перенесено в захищений блок; хост без доступного config root (CI runner без `/data`) отримує RUNTIME=недоступний замість аварійного завершення, тому CI job `moneyprinter-pinned-runtime` формує criterion report (#385 M5).
- `tests/test_issue_122_acceptance_report.py`: додано тест, що недоступний для створення engine означає відсутній runtime, а не падіння звіту.

## ПРАВИЛЬНА НАЗВА: 0.0.2.93
- `core/api/_internal.py`: додано opt-in propagate_client_errors для внутрішніх викликів, де 4xx upstream є результатом для викликача.
- `core/api/backups.py`: restore challenge/progress/confirm повертають 404/409/422 Backup Service замість узагальненої 502; відмова challenge не залишає durable restore fence.
- `tests/test_api.py`: перевірено pass-through 404/409/422, відкат стану, мапінг upstream 401/403 у 409, збереження 502 для 5xx і незмінність інших internal-роутів.
- `tests/test_backup_process_acceptance.py`: real-process CORE та Backup Service приймає RBAC 401/403, 404 challenge з відкатом стану, receipt format/encryption/size, відсутній receipt і tampered snapshot без мутації даних.
- `scripts/update-agent.py`: restart, явний rollback і автоматичний rollback після помилки apply виконуються через `run_fenced`; rollback отримує `VERTEP_UPDATE_STATUS_FILE`, тому ack корелює з операцією (#383 F1/F2).
- `tests/conftest.py`: disposable host consumer керує реально запущеним runtime-процесом із health endpoint; update/restart/rollback замінюють running instance замість запису marker-файла (#383 F1).
- `tests/test_core_rollout_coordinator.py`: перевірено фактичну заміну running instance для update/restart/rollback і зупинку consumer при cancel під час активного restart без відкладеного ефекту (#383 F1/F2).
- `tests/test_updates.py`, `tests/test_update_security.py`: тести оновлено під fenced restart/rollback.
- `tests/test_worker_roles.py`: прапорці `VERTEP_*_MODULE_ENABLED` і module-одинаки задаються через `monkeypatch`, тому більше не протікають у наступні тести (#386 C3).
- `tests/test_workflow_http_process.py`: після uninstall інвентар модулів має точно збігатися зі станом до install (#386 C3).
- `.github/workflows/ci.yml`, `scripts/qualify_bootstrap_lifecycle.py`, `tests/test_qualify_bootstrap_lifecycle.py`: додано CI job `bootstrap-lifecycle-acceptance` (amd64/arm64) для #384 B2; MPT CI додатково запускає `test_mpt_recovery`/`test_mpt_media_matrix` і формує criterion report (#385 M5).

## ПРАВИЛЬНА НАЗВА: 0.0.2.92
- Оновлено CI та release workflow (`.github/workflows/ci.yml`, `.github/workflows/release.yml`).
- Додано та оновлено тести: `test_backup_process_acceptance`, `test_browser_e2e`, `test_core_rollout_coordinator`, `test_moneyprinter_runtime`, `test_node_process_acceptance`, `test_release_qualification`, `test_worker_roles`.
- Оновлено `requirements.txt` та `scripts/moneyprinter-runtime-check.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.91
- `.github/workflows/ci.yml`: додано job `persistence-trust-acceptance` (Linux Docker: `test_apply_deployment_docker`, backup/restore, release qualification, trust caller, `qualify-release.py --docker`, evidence-артефакт) і job `moneyprinter-pinned-runtime` (регресії MPT bridge та збірка/запуск pinned MoneyPrinterTurbo); media-runtime тести отримали окремий `--basetemp`.
- `tests/test_apply_deployment_docker.py`, `tests/test_monitoring_scrape.py`: тести адаптовано до запуску на Docker-runner CI.

## ПРАВИЛЬНА НАЗВА: 0.0.2.90
- `core/models.py`: додано `owner`/`project`/`acl` до `ArtifactRecord`, `JobCreate`, `JobEvent`, `Job`.
- `lab/governance.py`: serialized governance (`serialized`, `RemoteRejected`, `issue_scope`, `_create_effect`, `get_issue`, `identifiers`), віддалена перевірка, резервування планів перенесення (`transfer-intents`), перевірка evidence (`evidence.verify`).
- `lab/api.py`/`cli.py`: `LAB_RESOURCE_URL`/`LAB_RESOURCE_TOKEN` для реального resource provider замість лише fake-режиму.
- `core/backup/`: додано `__main__.py`, `workflow.py`, оновлено `resume.py`, `snapshot.py`, `storage.py`.
- `lab/evidence.py`: новий модуль перевірки доказів з хешуванням, комітом SHA, артефактами та незалежною атестацією.
- `modules/`: оновлено `audio/image/text` модулі, `execution.py`, `manifest.yaml`.
- `tests/`: оновлено/додано тести lab (`test_lab_executor`, `test_lab_ir_acceptance`, `test_lab_api_auth`, `test_lab_sandbox_isolation`, `test_lab_web_e2e`, `test_lab_github_transport`, `test_lab_evidence_fixture`), module migration (`test_module_migration_integration`), workflow (`test_workflow_provider_http`, `test_workflow_backup_execution`).
- `scripts/vertep`, `vertep-cli.py`, `vertep.ps1`: оновлено CLI, resource-параметри, GPU-режим.
- `deploy/lab/Dockerfile.sandbox`, `docker-compose.yml`: оновлено sandbox-конфігурацію.
- `core/backup/workflow.py`, `lab/workspace.py`, `lab/policy.py`, `lab/state_store.py`, `worker/module_runtime.py`, `worker/role_executor.py`: оновлено відповідно до governance та resource-provider змін.

## ПРАВИЛЬНА НАЗВА: 0.0.2.89
- Виправлено CI job `media-acceptance`: evidence-каталог створюється до запуску pytest, а `--basetemp` винесено в `$RUNNER_TEMP`; тимчасові каталоги тестів більше не залежать від evidence-каталогу і помилка `FileNotFoundError ... runtime-tests` не виникає.
- Release `prepare`: compose acceptance `tests/test_apply_deployment_docker.py` задає реальний `HEALTHCHECK` для тестового worker, тому `wait_for_healthy` отримує фактичний health state замість 600-секундного таймауту.
- Release `prepare`: process acceptance `tests/test_backup_process_acceptance.py` завершує disposable uvicorn процес із kill-fallback, тому завислий graceful shutdown під час симуляції crash не валить тест.
- Release `prepare`: disposable PostgreSQL у `tests/test_workflow_postgres_state.py` використовує власний каталог unix socket (`-k`), а причина завершення процесу повідомляється разом із tail логу.

## ПРАВИЛЬНА НАЗВА: 0.0.2.88
- **#360 Voice (`i.0.0.3.60`)**: додано каталог stock `espeak-ng` (provider/model/language/voice/speed) у `services/tts_service.py`; непідтримувані комбінації відхиляються з 422, а вимірювання справжнього WAV підтверджують вплив voice/language/speed.
- **#360**: `core/api/tasks.py` перевіряє issued snapshot та чинний owner/lease до заміни файлів, реєстрації результату й ack; missing/mismatch/stale/foreign/expired result повертає 400/409 і не змінює прийнятий artifact, Worker/scene/queue ownership.
- **#360**: Voice loss/lease/restart відновлюється зі збереженням audio stage; cancel/stale/duplicate повертає 409, фактична assembly дає відео з декодованим audio stream і хешем Worker contract.
- **#361 Publisher (`i.0.0.3.61`)**: додано durability publication ledger у `publishers/base.py`: fsync intent до upload, persisted receipt до CORE ack, reconciliation за runtime identity; CORE restart не скасовує живий lease.
- **#361**: ambiguous/lost upload response зберігається як `UPLOADING`/`outcome_unknown`; повторний Worker не робить сліпий повтор upload, а невідомий результат не оголошується PUBLISHED.
- **#361**: результат публікації перевіряє receipt (job/task/channel/version/hash) і active owner/lease до cleanup/ack; retry використовує фактичний queue `not_before`, exhaustion обмежений, permanent/NOT_CONFIGURED не повторюються.
- **#361**: approved artifact доставляється в окремий filesystem Publisher-а з перевіркою access/version/hash/size/corruption до upload для п'яти чинних платформ.
- **#361**: OAuth у `publishers/oauth.py` зберігає encrypted credential state з expiry/refresh/scopes/revoke/reconnect; непридатні або revoked credentials блокують upload, а Settings показує ready/missing scopes/error без secrets.
- **#362 CORE access (`i.0.0.3.62`)**: додано `tests/test_core_access_acceptance.py` та actual-backend `tests/test_core_access_browser_e2e.py` для 30 погоджених resource×role×state клітинок; заборонена дія не змінює ресурс.
- **#362**: невідомий або пошкоджений state file більше не повертає дозвільний NORMAL, використовується EMERGENCY; header не показує NORMAL до першої authoritative відповіді, recovery використовує чинну `start_recovery` policy.
- **#362**: Browser перевіряє session/CSRF/logout, WAITING_FOR_SYSTEM, recovery health gate, transport faults і unknown state проти фактичного CORE без `page.route`.
- **#363 Providers і MPT Settings (`i.0.0.3.63`)**: provider switch у `core/provider_switch.py` виконує persist→deliver→apply→verify з журналом транзакції, повторним task і restart; невдала активація повертає попередній effective config на CORE і Worker.
- **#363**: недоступний MPT не переходить мовчки в Native, snapshot і secrets не потрапляють у Job/logs; busy Worker не змінює config активного task, непідтверджене відновлення повертає 503.
- **#364 Node і Setup (`i.0.0.3.64`)**: enrollment після втраченої response проходить штатний retry без дублювання node identity; старий JWT відхиляється, renew/revoke працюють через API.
- **#364**: readiness і self-test семи ролей походять з actual runtime probes, Full Self-Test фіксує durable audit, stale/revoked/UNKNOWN не вважаються ready.
- **#364**: Setup/Fleet Browser проходить deployment request→manifest→enrollment→reload, реальні 403/423 і retry; role matrix зараховує лише обов'язкові PG/Redis/Ollama/GPU/Docker checks.
- **#365 MPT pinned upstream (`i.0.0.3.65`)**: додано `docker-compose.moneyprinter.yml` (optional profile `moneyprinter`, pinned Dockerfile, Linux/amd64, окремий tasks volume, Docker secret, digest gate), оновлено `.dockerignore` і `docs/moneyprinter-runtime.md`; compose profile/merge/validation проходять.
- **#365**: report `scripts/issue-122-acceptance-report.py` розділяє докази `unit_or_disposable` і `pinned_runtime`; фактичний pinned execution лишається BLOCKED, бо на host відсутні Docker Engine/BuildKit, digest не вигадувався.
- **#366 CORE composition root (`i.0.0.3.66`)**: `core/app.py` скорочено до 56 рядків; auth/session, SSE, Telegram, system API, lifespan і web UI mounts винесено в `core/api/auth.py`, `core/api/events.py`, `core/api/telegram.py`, `core/lifecycle.py`, `core/runtime.py`, `core/web_ui.py`.
- **#366**: прибрано `core.app` imports, `sys.modules` runtime coupling і re-export shims з `core/telegram/handlers.py`; відновлено `POST /api/session`, збережено dispatch table і wait helpers.
- **#366**: додано `tests/test_app_structure.py` (line budget, заборонені залежності, повний method/path snapshot, заборона top-level mutable) та `tests/test_executor_isolation.py`; snapshot маршрутів зафіксовано в `tests/fixtures/api-routes-before-366.json`.
- **#367 Architecture contracts (`i.0.0.3.67`)**: review шести контрактів зафіксовано в `docs/architecture/contracts-review-367.md` з Git blob версіями та уточненнями retry/timeout/lease/module signature; пакет погоджено власником 29.10.2026.
- **#368 Architecture 2.0 execution (`i.0.0.3.68`)**: Workflow Engine виконує DAG через Dispatcher/Worker (`core/workflow/*`, `core/dispatcher.py`, `worker/protocol/transport.py`) з parallel/retry/timeout/pause/approval/revision і persisted state у file/Redis/PostgreSQL (`core/workflow/database_state.py`).
- **#368**: module system (`core/module/packages.py`, `worker/module_runtime.py`, CLI `vertep module install|info|list|uninstall`) приймає лише підписані Ed25519 packages від довіреного signer, перевіряє SemVer/dependencies/capabilities і блокує dispatch після uninstall.
- **#368**: версійний CORE↔Worker протокол (`core/api/workflow_execution.py`, `worker/protocol/handler.py`) виконує registration/assignment/claim/progress/result/renew/cancel з lease generation, одним owner і відхиленням stale result.
- **#368**: GPU routing (`core/gpu/backends.py`, `core/gpu/router.py`, `worker/gpu_routing.py`) використовує налаштований allowlist/priority/readiness/capacity для local_model/lab/ollama/comfyui/openai, зберігає local-only режим і показує вичерпання providers як явну помилку task.
- **#368**: Telegram пропонує погоджений workflow template до старту генерації (`core/telegram/workflows.py`); legacy generation pipeline не змінений.
- Додано acceptance-документи `docs/core-access-acceptance.md`, `docs/provider-node-acceptance.md`, `docs/voice-publisher-acceptance.md`, `docs/mpt-composition-acceptance.md`, `docs/architecture/execution-acceptance-368.md`.
- CI: `browser-e2e.yml` запускає нове recovery/enrollment/OAuth Browser покриття, `ci.yml` додає workflow PostgreSQL state і delivery/voice/publisher process acceptance.
- Прибрано тимчасові `releases/audit-*.md` і `releases/evidence-*.md` попередніх версій; їхні висновки перенесено в документи приймання.

## ПРАВИЛЬНА НАЗВА: 0.0.2.87
- Оновлено робоче дерево відповідно до поточних змін у main.
- Додано документацію та тести приймання для trust/persistence/surface/web/gpu/text.
- Виправлено роботу з API логів, задач, бекапів, системних маршрутів та оновлення браузерних тестів.
- Покращено медіа-приймання та звітність.

## ПРАВИЛЬНА НАЗВА: 0.0.2.86
- Повністю переписано README відповідно до поточних CORE/Worker, Web UI та session API, provider layer, MoneyPrinterTurbo, модульної архітектури й окремої LAB.
- Уточнено production і source/demo встановлення, межі реального приймання `ir`, правила публікації та вимоги до evidence.
- Видалено 12 погоджених одноразових patch/debug-файлів, дублікатів тексту Issue та застарілий WORKPLAN.md.
- Виправлено посилання на розділи AGENTS.md й опис структури документації.
- Узгоджено VERSION із наступним номером після commit 0.0.2.85: 0.0.2.86; історію Git і попередні tags не змінено.
- Відновлено атомарне збереження provider overrides, втрачене в 0.0.2.85, та коректне відновлення змінних процесу під час rollback engines.
- Media acceptance порівнює provenance прогону окремо від test_id рядка, зберігаючи відмову для різних SHA, версій, конфігурацій і run_id.
- Telegram restart зберігає runtime_instance_id із підтвердженого стану вузла; crash/replay helper оновлено після перенесення callback handlers.
- Виправлено Browser mock історії Runner з query-параметрами та підключення API до реальної тестової Redis-черги з коректними лічильниками після втрати Worker.

## ПРАВИЛЬНА НАЗВА: 0.0.2.85
- `core/app.py`: виправлено відступи `POST /api/session` — обробка Basic-автентифікації, яка після 0.0.2.84 опинилась у недосяжному блоці, знову виконується.
- `core/provider_switch.py`: збереження provider overrides замінено на snapshot попередньої конфігурації (`provider-overrides.previous.json`); атомарний запис overrides при цьому втрачено (відновлено в 0.0.2.86).

## ПРАВИЛЬНА НАЗВА: 0.0.2.84
- `core/app.py`: повернуто `POST /api/session` після перенесення коду — Basic-автентифікація, cookie `vertep_session` і `vertep_csrf`, `401` для відсутнього, непідтримуваного або невірного заголовка.
- Додано тимчасовий `test_import.py` (перевірка версії pytest).

## ПРАВИЛЬНА НАЗВА: 0.0.2.83
- Telegram-логіку (callback handlers, обробники повідомлень, polling) винесено з `core/app.py` у новий пакет `core/telegram/` (`handlers.py`, `__init__.py`) без імпорту `core.app` (Issue #110 Phase D).
- `lab/role_profiles.md`: доповнено профілі ролей лабораторії.

## ПРАВИЛЬНА НАЗВА: 0.0.2.82
- `AGENTS.md`: додано розділи 4.8.2 «Великі Issue та поетапне виконання» і 4.8.3 «Заборона передчасного припинення технічної роботи».
- `core/workflow/engine.py`: відновлення кешу Job із persisted checkpoints під час старту; у задачах зберігаються `dependencies` і `type`.
- `core/app.py`: прибрано вбудований `POST /api/session`; `core/integration/architecture_20.py` імпортує `Dispatcher` із `core.dispatcher`.
- Додано `scripts/rollback_manager.py` (каркас запиту rollback через маркери оновлення), `WORKPLAN.md`, `lab/role_profiles.md` і `tests/test_module_migration_integration.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.81
- Додано `GET`/`POST /api/system/state` у `core/api/system.py` — незмінний method/path контракт стану системи (Issue #168.2): GET повертає поточний стан, POST переводить систему в `EMERGENCY`.
- Додано `PUT /api/workers` у `core/api/workers.py` — незмінний method/path контракт оновлення worker (Issue #168.2) з валідацією payload та 404 для невідомого вузла.
- Publisher-адаптери Instagram, Threads і TikTok повертають `remote_id` та `url` у receipt публікації.
- Розширено `tests/test_gpu_media_fixtures.py`: чистий Python-декодер зображень/відео (`decode_png`, `decode_mp4_frame`, `MediaDecodeError`) з розбором box-дерева ISO BMFF, sample-таблиць, `avcC`/SPS та IDR-slice; тести позитивного декодування, відмови на junk/обрізаних/пошкоджених даних, детермінованості фікстур і крос-перевірки з FFmpeg.
- Оновлено `tests/test_publisher_durable_reconciliation.py`: durable reconciliation після втраченого ack і рестарту (`publication_results`/`published_channels`, очищений `publish_intent`) та виміряний `not_before` backoff через реальний `/api/tasks/result`.
- Відновлено `GET /api/system/installation-manifest` у `core/api/system.py` — маршрут було випадково втрачено під час рефакторингу 0.0.2.79 (регресія, зафіксована `tests/test_second_spec.py`).
- Узгоджено мок `report_to_github` у `tests/test_real_tests.py::test_green_web_run_flow_full_lifecycle` з контрактом реального runner'а — звіт зберігається на прогоні.

## ПРАВИЛЬНА НАЗВА: 0.0.2.80
- Реалізовано завершення rollback та actual Browser flow для Issue i.0.0.3.18
- Реалізовано actual enrollment та measured Browser acceptance для Issue i.0.0.3.19
- Виправлено _make_worker capabilities та worker enrollment flow
- Додано MPT task/queue proof та Settings Browser guards
- Реалізовано worker activation failure test recovery
- Додано provider/task/preview та MPT settings/secret reference

## ПРАВИЛЬНА НАЗВА: 0.0.2.79
- Витягнуто логіку System API (оновлення, відновлення, ролі, моделі, сертифікати, операції, самотестування) з `core/app.py` у окремі модулі `core/api/system.py`, `core/api/backups.py`, `core/api/operations.py`, `core/api/certificates.py`, `core/api/_internal.py`; `core/app.py` лишає лише реєстрацію роутерів.
- Додано endpoints для роботи з моделями Ollama: `GET /api/system/models`, `GET /api/system/models/nodes`, `POST /api/system/models/pull`, `POST /api/system/models/pull/{operation_id}/cancel`, `DELETE /api/system/models/{name}` — ідемпотентний pull/delete з placement на вузол і poll через `/api/operations/{operation_id}`.
- Додано `POST /api/system/test` (scope `quick`/`full`) — централізований самотест системи з перевірками стану вузлів.
- Додано `core/engine_config.py` — ефективна конфігурація VideoEngine (`selected`/`effective`/`config_revision`/`agree`).
- Додано `core/telegram/__init__.py`.
- Додано тести: `tests/test_node_setup_readiness.py` (Issue #294 — measured enrollment, runtime_status matrix, self-test fail-closed), `tests/test_mpt_recovery.py`, `tests/test_system_state_mutation_matrix.py`, `tests/test_storyboard.py`, `tests/test_real_tests.py`, `tests/test_queue_redis_contract.py`, `tests/test_provider_switch.py`, `tests/test_core_rollout_coordinator.py`, `tests/test_api_client_contracts.py`, `tests/test_browser_e2e.py`, `tests/test_gpu_http_pipeline.py`, `tests/test_workflow_engine_checkpoint.py`.
- Оновлено Web UI: `health.component.ts`, `logs.component.ts`, `dashboard.component.ts`, `jobs.component.ts`, `workers.component.ts`, `real-tests.component.html`.
- Оновлено `worker/service.py`, `core/storyboard.py`, `core/api/real_tests.py`, `core/api/settings.py`, `core/module/registry.py`, `core/real_tests/runner.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.78
- Додано Architecture 2.0 Dispatcher з shadow mode (`core/dispatcher.py`): `TaskRequest`/`TaskResponse`, `Dispatcher` з паралельною routing-логікою role worker + module worker, parity comparison і rollback на role path; `core/dispatcher/dispatcher.py` вилучено.
- Додано `scripts/verify-runtime-identity.py` — збірка і перевірка runtime image без checkout (build-arg `VERTEP_VERSION`/`VERTEP_RELEASE_SHA`/`VERTEP_ENVIRONMENT`).
- Розширено `core/backup/__init__.py`, `core/backup/resume.py`, `core/backup/snapshot.py`, `core/backup/storage.py` — покращення resume/snapshot/state.
- Оновлено `core/workflow/engine.py`, `core/workflow/state.py`, `core/storyboard.py`, `core/real_tests/runner.py`, `core/api/real_tests.py`, `scripts/core-rollout-coordinator.py`.
- Додано тести: `tests/test_architecture_20_integration.py`, `tests/test_backup_confirmation_progress.py`, `tests/test_backup_module_state.py`, `tests/test_dispatcher_shadow.py`, `tests/test_gpu_media_fixtures.py`, `tests/test_module_registry.py`, `tests/test_publisher_durable_reconciliation.py`, `tests/test_runner_browser_e2e.py`, `tests/test_voice_issued_result.py`, `tests/test_workflow_engine_checkpoint.py`, `tests/test_browser_e2e.py`, `tests/test_real_tests.py`, `tests/test_release_qualification.py`, `tests/test_queue_redis_contract.py`, `tests/test_bootstrap_wizard.py`, `tests/test_core_rollout_coordinator.py`, `tests/test_no_secrets_acceptance.py`.
- Додано `characters/char-contract/` (character.json, system_prompt.txt, voice.json) як приклад контракту персонажа.
- Оновлено `bootstrap.sh`, `.github/workflows/browser-e2e.yml`, `.github/workflows/ci.yml`, Web UI (`dashboard`, `jobs`, `real-tests`, `settings`, `workers`).

## ПРАВИЛЬНА НАЗВА: 0.0.2.77
- Додано модульну архітектуру: `core/module/discovery`, `manifest`, `registry`.
- Додано workflow DSL, engine та state management (`core/workflow/`).
- Додано GPU provider інтерфейси, router та registry (`core/gpu/`), контракти провайдерів.
- Додано backup модулі: resume, snapshot, storage, `core/backup/`.
- Додано контракти архітектури: artifact, backup_restore, core_worker_protocol, gpu_provider, module, workflow_dag.
- Додано модулі `modules/audio`, `modules/image`, `modules/text` з маніфестами та логікою.
- Додано worker roles: `gpu_node`, `text_node`, `voice_node` та протокол handler.
- Оновлено лабораторію: `lab/api.py`, `lab/cli.py`, `lab/governance.py`, `lab/orchestrator.py`, `lab/qualification_run.py` — покращення policy, heartbeat, токен-бухгалтерії та numeric reservation.
- Оновлено `deploy/lab/Dockerfile.sandbox` — копіювання lab коду.
- Додано тести: audio_module, image_module, text_module, backup_restore, worker_roles, lab_sandbox_isolation.

## ПРАВИЛЬНА НАЗВА: 0.0.2.76
- Оновлення робочого дерева після попереднього пушу.


## ПРАВИЛЬНА НАЗВА: 0.0.2.75
- Виправлено логіку завдань та API, оновлено налагодження логування та публікації, додано перевірки безпечності та контракти веб-інтерфейсу.


## ПРАВИЛЬНА НАЗВА: 0.0.2.74
- Оновлено bootstrap.sh: прив'язані версії Docker та Docker Compose для Ubuntu 24.04, додано перевірку після встановлення.
- Додано асинхронний запуск реальних тестів у core/api/real_tests.py для live progress у веб-інтерфейсі.
- Додано endpoint /api/real-tests/runs/{test_run_id}/progress (Issue #188.2) для polling прогресу.
- Додано endpoint /api/errors/collect для збору сторінок помилок з Web UI.
- Додано GlobalErrorHandlerService у web-v2 — централізований обробник помилок Angular з відправкою даних до backend.
- Оновлено web-v2 реальні тести: getRunProgress замість listRuns, прогресовий polling.
- Додано та оновлено тести: real_tests, backup_restore_durable, bootstrap_wizard, browser_e2e, comfyui_runtime_inventory.

## ПРАВИЛЬНА НАЗВА: 0.0.2.73
- Commit та push усіх незакомічених змін
- Оновлено VERSION та CHANGELOG
- Додано release notes для нової версії

## ПРАВИЛЬНА НАЗВА: 0.0.2.72
- Оновлено VERSION та CHANGELOG для версії 0.0.2.72
- Додано тести GPU runtime inventory delivery
- Виправлено робота role_executor worker
- Оновлено core/api та scripts
- Додано/modifed тести acceptance

## ПРАВИЛЬНА НАЗВА: 0.0.2.71
- Оновлення web-v2 та backend для durable Telegram acceptance, lab web Docker, update security.
- Виправлення jobs/tasks/api/app, image_storyboard, models, telegram_callbacks, update_manager.
- Нові тести: telegram durable acceptance, lab web e2e, media browser e2e, update browser e2e.
- Додано deploy/lab/web/app та telegram transport fixtures.

## ПРАВИЛЬНА НАЗВА: 0.0.2.70
- Issue ir.0.0.2.52 (#252) — Lab: підготовка кваліфікації реальної VM/GPU isolation, production-priority і 24/7 режиму. `lab/qualification.py` (нове): каталог рядків R1–R6 з обов'язковими фактами, канонічним текстом очікування та потрібними правами власника; схема evidence row і машино-читний валідатор, який відхиляє неповні рядки, короткий SHA, артефакт без `sha256`, `SKIPPED`/`MOCK`, секрети в доказі та верифікацію самим виконавцем; загальний вердикт `PASS` лише коли всі рядки повні.
- `lab/qualification_run.py` (нове): реальні collector'и стенду (версія, повний SHA, digests образів, host/OS/CPU/RAM/SSD, контейнер і Docker, негативні ізоляційні проби production-шляхів, egress allowlist, відсутність GPU passthrough, VRAM через `nvidia-smi`) та раннери рядків R1–R6: вимірювання lease на production-priority endpoint (deny без lease, queue/reservation, heartbeat/revoke, release ack, VRAM до/після), fault-сценарії (connection loss, заборона GPU без lease, реконфіляція lease після restart, finally-release), перший actual audit в ізольованій Git copy через реальний role-executor, перевірка 24/7 activation і budgets; невиміряне фіксується як `BLOCKED` із конкретною причиною, ніколи як `PASS`.
- `scripts/qualify_lab.py` (нове): CLI `--plan` (каталог рядків і відсутні передумови — не доказ), `--collect` (збір доказів на стенді), `--validate` (незалежна перевірка наявного документа); код 0 лише за повного `PASS`, каталог доказів за замовчуванням поза робочим деревом.
- `docs/lab-qualification.md` (нове): процедура R1–R6 — передумови стенду, потрібні права власника, дії оператора на кожному рядку, формат доказу, правила валідатора, коди виходу та заборони (deploy, GPU-операції, production-priority, 24/7 activation і публікація залишаються за власником).
- `tests/test_lab_qualification.py` (нове): 39 тестів — цілісність каталогу, правила валідації рядка, матриця доказів (усі рядки потрібні для `PASS`), collector'и, раннери (`BLOCKED` без endpoint, активації та незалежної верифікації) та CLI (план не є доказом, `validate` відхиляє неповний документ).

## ПРАВИЛЬНА НАЗВА: 0.0.2.69
- Issue i.0.0.2.50 (#250) — Lab: фактичне виконання, погодження та recovery-safe governance. `lab/executor.py` (нове): клієнт role-executor за контрактом `role-executor/1` з перевіркою ізоляції перед відправкою, fail-closed без явного endpoint (`LAB_ROLE_EXECUTOR_URL` + `LAB_ROLE_EXECUTOR_ENABLED`), окремим повідомленням про таймаут.
- `lab/roles.py` (нове): розбір `lab/role_profiles.md` (рівно 8 профілів) і рольова матриця прав — `reviewer` лише read-only, `qa` не виконує зміни.
- `lab/policy.py`: `decide()` враховує роль; grant прив'язаний до subject, оточення, версії scope, терміну дії та revokable; `request_rights()` ніколи не видає grant, а лише записує запит; `validate_lab_finding()` пропускає лише підтверджені дефекти/регресії/порушення безпеки; `reserve_identifier()` видає номера з єдиної наскрізної серії `A.B.C.D`.
- `lab/orchestrator.py`: рольовий executor обов'язковий — без нього запуск `BLOCKED`, а не `COMPLETED`; результат реального виклику записується в звіт; lease звільняється у `finally`; стан і hand-off переживають рестарт.
- `lab/governance.py`: `create_issue()` виконує послідовність «ідемпотентність → duplicate check → резерв номера → gate → транспорт → тривалий запис» (рівно один `i`/`ir`/`var` на погодження, `var` без погодження нічого не породжує); `submit_ir_evidence()` вимагає version, commit, environment, expected, actual, незалежного reviewer і повністю зелені лічильники тестів; `delegate_close_ir()` закриває `ir` лише за повним доказом; `consolidate_ir()` виконує порядок §4.7 (plan → authorise → create → перевірка зв'язків і повноти → close джерела) без втрат і дублів; `probe_surface()` пояснює відмову без побічного ефекту.
- `lab/api.py`: видача grant і revoke вимагає автентифікації власника (`LAB_OWNER_TOKEN` + `X-Lab-Owner-Token`), `approved_by` береться з автентифікованої особи `LAB_OWNER_IDENTITY`; додано єдині ендпоїнти для `i`/`ir`/`var`, `lab`-знахідок, evidence, делегованого закриття, консолідації, rights-запитів і read-only зондування поверхонь.
- `lab/cli.py`: owner-акції (grant, revoke) вимагають пред'явлення секрету власника (`--owner-token` має збігатися з `LAB_OWNER_TOKEN`), а identity погоджувача береться з автентифікованої конфігурації — `approved_by` більше не є доказом повноважень; додано команди `rights-request`, `create-issue`, `lab-issue`, `gpu` та явний `--role-executor-url`.
- `lab/governance.py`: `GitHubApiTransport` (нове) — реальний транспорт поверх GitHub REST API з мінімальним токеном, налаштованим `LAB_GITHUB_API_URL` (контрольоване середовище) і `default_transport()`; без токена й репозиторію транспорт лишається dry-run, а кожна відповідь містить `dry_run`.
- `lab/api.py`, `lab/cli.py`: сервісні поверхні використовують `default_transport()`, тому публікація можлива лише заявленим owner-конфігурацією.
- `deploy/lab/docker-compose.yml`: `lab-control` отримує `LAB_OWNER_TOKEN`, `LAB_OWNER_IDENTITY`, `LAB_GITHUB_TOKEN`, `LAB_GITHUB_REPOSITORY`, `LAB_GITHUB_API_URL`; недовірений `lab-sandbox` їх не отримує, тому агент не може видавати grant чи публікувати.
- `scripts/lab-orchestrator.py`: role-executor і resource provider резолвляться явно — без endpoint запуск блокується, а fake provider вмикається лише прапорцем `--fake-provider`/`--gpu`.
- `lab/notifications.py`, `lab/reports.py` (нові): сховище налаштувань важливості сповіщень і збірник комбінованого звіту лабораторії; зміни `lab/api.py` підтримують ці ендпоїнти.
- `tests/test_lab_github_transport.py` (нове): реальний транспорт проти контрольованого GitHub HTTP endpoint — створення issue, пошук дублікатів, коментар і закриття, відмова 403, недоступний endpoint, відсутність токена в помилці та публікація через `Governance` без дублювання.
- `tests/test_lab_resource_transport.py` (нове): 10 сценаріїв `client → авторизований resource API` (status, request, heartbeat, release, grant/deny, expiry, revoke, втрата з'єднання, рестарт) на реальному локальному HTTP endpoint; відсутність lease забороняє inference, release відбувається у `finally`.
- `tests/test_lab_rights_requests.py` (нове): rights-запит фіксується, але не видає grant; запит на заборонену дію відхиляється; revoke та expiry діють fail-closed.
- `tests/test_lab_cli.py` (нове): grant/revoke вимагають секрету власника, identity береться з `LAB_OWNER_IDENTITY`, суперечливий `--approved-by` відхиляється; grant створює рівно один `i`.
- `tests/test_lab_deployment.py`: ізоляція тепер доводиться на **постачальних** `deploy/lab/docker-compose.yml`, `deploy/lab/docker-compose.web.yml` і Dockerfile — жодного production-шляху, Docker socket чи production-секретів, власні `lab-` volumes, опубліковані порти лише на loopback, а `lab-sandbox` не отримує owner-секрети.
- `tests/test_lab_executor.py`, `tests/test_lab_orchestrator.py`: додано перевірки таймауту — повільний endpoint не дає `COMPLETED`, а вичерпаний час циклу блокує запуск до будь-якого виклику ролі.
- `docs/lab.md`, `docs/lab-checklist-etap5.md`, `docs/lab-checklist-etap6.md`, `docs/lab-checklist-etap7.md`: описано owner-секрет замість `--approved-by`, налаштування транспорту GitHub і межі dry-run.

## ПРАВИЛЬНА НАЗВА: 0.0.2.68
- `deploy/lab/web/nginx.conf`: усі тимчасові каталоги nginx (`fastcgi`, `uwsgi`, `scgi`) перенесено до `/tmp`, щоб образ стартував на read-only rootfs — раніше nginx не міг створити `/var/cache/nginx/*` і завершувався з кодом 1.
- `tests/test_lab_web_docker.py`: діагностика падіння контейнера тепер включає stderr журналів (`docker logs`), тому помилка старту nginx видима в звіті.

## ПРАВИЛЬНА НАЗВА: 0.0.2.67
- `tests/test_lab_web_docker.py`: опублікований порт контейнера тепер очікується, а не зчитується одноразовим `docker inspect` — bind ephemeral-port з'являється лише після старту контейнера; каталог browser-assets створюється з режимом 0755 у системному temp, бо pytest-каталоги мають 0700 і недоступні непривілейованому користувачу контейнера; при таймауті до звіту додаються стан і логи контейнера.

## ПРАВИЛЬНА НАЗВА: 0.0.2.66
- Issue i.0.0.2.51 (#251) — Docker-частина Web-панелі лабораторії: додано `deploy/lab/Dockerfile.web` (nginx-image з read-only rootfs, без production Web UI; готова browser-збірка підключається окремим bind mount) та `deploy/lab/web/nginx.conf`.
- `deploy/lab/web/nginx.conf`: роздача SPA з `no-store` для `index.html`, проксі `/api/lab/` до Lab API без зміни `Authorization` і cookies, `/healthz` та `/readyz` (503, коли немає `index.html`), невідомі `/api/` шляхи повертають 404 замість index-сторінки.
- `deploy/lab/docker-compose.web.yml`: standalone-пакування Lab API і Web — окремі state volume і network, без Docker socket, production volumes/secrets і GPU; `LAB_WEB_DIST` обов'язковий (`create_host_path: false`), listener лише на loopback.
- `deploy/lab/web/README.md`: інструкція складання й запуску та чіткі межі — це Docker-частина #251, а не приймання Angular UI.
- `tests/test_lab_web_docker.py`: disposable-перевірка на реальних контейнерах — compose-конфігурація та ізоляція, readiness, SPA fallback, проксі авторизації; без Docker тест пропускається.

## ПРАВИЛЬНА НАЗВА: 0.0.2.65
- `tests/test_lab_api_auth.py`: тести laboratory API більше не використовують production-шляхи `/srv/vertep-lab/repo` і `/var/lib/vertep-lab` — `create_app()` викликається з тимчасовими `state_dir` і `workspace_root`, тому набір тестів проходить на CI-раннері без root-прав.

## ПРАВИЛЬНА НАЗВА: 0.0.2.64
- Telegram polling: виправлено `NameError` у `adapters/telegram.py` — `TelegramPollingService` тепер коректно визначає `config_root()`, створює директорію конфігурації під час збереження offset і більше не блокує старт FastAPI (`vertep-core-1`); додано тести на явний `offset_file` та відсутню директорію.
- `core/app.py`: Telegram-колбеки `approve`/`reject` і `publish_channel`/`publish_all` захищені від повторного виконання через `claim_callback`/`complete_callback`; помилка обробки фіксується статусом `FAILED` і не лишає операцію незакритою.
- `lab/api.py`: видача grant вимагає автентифікації власника — `LAB_OWNER_TOKEN` і заголовок `X-Lab-Owner-Token`; `approved_by` береться з автентифікованої особи `LAB_OWNER_IDENTITY`, а не з тіла запиту; типовий ресурсний провайдер більше не підставляється.
- `lab/policy.py`: grant відхиляє самопідтвердження (`approved_by` дорівнює actor) і оточення поза `lab`/`test`.
- `lab/governance.py`: додано `submit_ir_evidence` (обов'язкові version, commit, environment, expected, actual, reviewer) та `delegate_close_ir` (owner-delegated close лише за активним grant і повним доказом).
- `lab/orchestrator.py`: оркестратор виконує задачу через фактичний executor, зберігає результат у звіті та переводить задачу у `FAILED` при помилці виконання.
- Issue i.0.0.2.50: додано тести `tests/test_lab_api_auth.py`, `tests/test_lab_executor.py`, `tests/test_lab_isolation.py`; розширено `tests/test_api.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.63
- Відновлено послідовну нумерацію CHANGELOG і врахування кожного commit під час вибору наступної версії; додано regression tests для дублікатів, commits без версії та зайнятих remote tags.
- Збережено порожню поточну storyboard revision при recovery; валідація Voice result використовує issued-task snapshot до побічних ефектів.
- Provider configuration відхиляє відсутній Worker ack; readiness Publisher враховує відомі OAuth scopes, а перед upload перевіряються заявлені hash і size artifact.
- Посилено перевірки snapshot receipt і safe-state перед restore; звільнення restore guard перевіряє власника.
- Runtime bundle містить SHA256SUMS усіх файлів; release qualification перевіряє наявність checksum-файла. Додано перевірку фактичних checksum-значень у тесті збирача.
- Ізольовано unconfigured setup fixture від /data/config та виправлено очікуваний Redis worker-loss результат; розширено Publisher і release qualification fixtures.

## ПРАВИЛЬНА НАЗВА: 0.0.2.62
- Виправлено перевірку повного набору поточних scene artifacts: відсутність потрібного типу блокує reassembly для image і video Jobs.
- Посилено перевірку PNG (розміри, CRC, IDAT) та MP4 (video track); узгоджено контракти й regression fixtures для GPU/assembly/Voice.
- Dead-letter вилучає task із inflight у Redis і локальній черзі; Docker Compose inventory використовує --no-trunc для повних container IDs.
- Оновлено відповідні regression tests і правила збереження файлів у AGENTS.md.

## ПРАВИЛЬНА НАЗВА: 0.0.2.61
- Issue #238 (#192.4) — витік стану моніторингу між тестами: `tests/conftest.py` `reset()` тепер очищає `system-state.json`, `status.json`, `deployment-status.json`, `requests/*.json` і `node-registry.json`, щоб не-NORMAL стан системи, неvíкликане оновлення або зареєстрований вузол не створювали лівий алерт у `/api/alerts` іншого тесту.
- Issue i.0.0.1.69 (доповнення) — `sock.shutdown(socket.SHUT_RDWR)` перед `response.close()` у `_close_on_cancel` (`core/pull_executor.py` і `worker/service.py`) перериває читача, заблокований у `recv` на кожній платформі; тест чекає на очистку реєстру скасування замість миттєвої перевірки.

## ПРАВИЛЬНА НАЗВА: 0.0.2.60
- Issue #110 Phase C — системний API: `system_router` підключено до `core/app.py` замість повторних інлайн-маршрутів; видалено конфліктуючі інлайн-хендлери оновлення, відновлення, ролей, rolling update, статусу вузла та перезапуску; оновлено тести `tests/test_app_structure.py` і `tests/test_admin_recovery_and_configs.py`.
- Issue #230 — стійке підтвердження дії актора через зв'язок колбека з операцією: `claim_callback` приймає `operation_id` і перевіряє термінальний стан операції через `get_operation`; додано `link_operation(callback_id, operation_id)`; `core/app.py` імпортує `link_operation`, мапу `_ACTION_TO_OP_TYPE` та допоміжний `_link_callback_to_operation`; додано тести у `tests/test_telegram_system_operations.py`.
- Issue #231 — delegation-шіма `system_restart` у `core/app.py`, що пересилає виклик у `core.api.system.system_restart`.
- Issue #236 — активний прогрес і довга історія через actual API у веб-компоненті реальних тестів: `confirmRun` чекає прогону через polling `listRuns()` (progress/status) замість відразу `next:load()`; додано приватний `pollRunCompletion`.
- Також додано тести системи оновлення/відновлення у `tests/test_features.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.59
- Відновлення відео (Issue #81 R2, #119, #82): `_finalize_video_regenerate`, `_notify_video_regeneration`, `_collect_reassembly_inputs` перенесено з `core/app.py` у `core/pipeline.py`; `core/app.py` залишає делегуючі шіми, `core/api/jobs.py` імпортує з `core.pipeline`; збірка використовує лише поточний зареєстрований артект сцени з перевіркою SHA256, без тихого віддачу до історичних версій.
- Системний API (Issue #110 Phase C): `core/api/system.py` витягнуто з `core/app.py` з реальною реалізацією оновлення, відновлення, ролей, rolling update, перезапуску та статусу вузла замість заглушок.
- Перезапуск Telegram-polling (Phase B): обробник перезапуску відкрито для `core/api/*` через `telegram_pump`; `core/api/settings.py` використовує `restart_polling()`.
- Rolling update самоперевірки (Issue #53, #15): застрілели PASSED-результат більше не схвалить іншу цільову версію; порівняння `checked_at >= phase_started` (допускається рівність для грубих годинників хоста).
- Жорстка перевірка медіа (Issue #178.3): `worker/role_executor.py` — ftyp-бокс має далі заголовок наступного боксу; PNG вимагає повний потік чанків IHDR/IDAT/IEND.
- Голосовий каталог fail-closed (Issue #198/#165.1): `worker/service.py` та `services/tts_service.py` оголошують лише `espeak-ng`; прибрано `mock` та `none`.
- Бюджет лабораторії: `openai` винесено з `PAID_PROVIDERS` у `EXTERNAL_PROVIDERS`, вимагає `LAB_OPENAI_BASE_URL`; додано `EXTERNAL_PROVIDERS`.
- Додано тести та документацію лабораторії (`lab/`, `docs/lab-checklist-*.md`, `docs/lab-gpu-contract.md`, `tests/test_lab_*.py`, `tests/test_app_structure.py`).

## ПРАВИЛЬНА НАЗВА: 0.0.2.58
- Issue #197 — уникнення повторного публікування і втрати черги задач після перезапуску CORE: `recover_after_restart` очищає всі вказівники на вJournal задач (TTS, голосове, публікацію, расказронку, сценарій) і фіксує перерву перезапуску в аудіotreil; бюджет спроб storyboard прив'язується до конкретної версії з закріпленою ревізією; валідація контракту TTS виконується за voice-task snapshot з моменту чергування, а не за живим конфігом персонажа.
- `core/pipeline.JobStore.save_worker` оновлює внутрішній індекс робітників за ім'ям вузла; `core/pull_executor` читає тіло помилки Ollama через `response.read()`; матриця провайдерів публікації отримує прапор `configured`.
- Додано тести `tests/test_model_pull_http.py` (контрольний HTTP доказ циклів pull моделі) та `tests/test_system_state_mutation_matrix.py` (матриця мітацій стану системи UI/API); розширено `tests/media_harness.py`, `tests/test_api.py`, `tests/test_browser_e2e.py`, `tests/test_features.py`, `tests/test_full_media_harness.py`, `tests/test_provider_matrix.py`, `tests/test_provider_switch.py`, `tests/test_storyboard.py`, `tests/test_voice_acceptance.py`.
- Оновлено веб-компоненти `web-v2` (brands, characters, policy.service, workflows, rbac.spec).

## ПРАВИЛЬНА НАЗВА: 0.0.2.57
- Issue i.0.0.1.69 — Model pull lifecycle: локальний та node pull досягає COMPLETED лише за явною термінальною подією `success`; EOF без неї — FAILED, а не COMPLETED; cancel закриває застряглий transport одразу; пізній результат/помилка не переписує термінальний стан (COMPLETED/FAILED/CANCELLED фінальні).
- Issue i.0.0.1.62 — Storyboard results: повний payload (усі обов'язкові поля, типи, схема StoryboardVersion) перевіряється до будь-якої мутації history/Job/cleanup/ack; missing title/description/hashtags/prompt_version/model, неправильні типи чи invalid scene list дають контрольовану відмову, що зберігає попередню pending/approved history, task/lease і стан Worker.
- Issue #160 — Backup diagnostics: proxy-шляхи CORE дають санітизовані 502/504/503 без внутрішнього URL чи raw body; browser E2E запускає реальний Backup service для наскрізного smoke через справжній backend.
- Issue #167 — OAuth scopes: `_record_scopes` зберігає scopes з токен-refresh відповіді (str/list) і не очищає відомі scopes, коли відповідь їх не містить; revoke подає refresh або cached access token і ніколи не порожній token.
- Issue #168/#109/#114 — Auth fail-closed: AdminAuthMiddleware для незаконфігурованого бекенду відкриває лише setup/health/webhook/register і повертає 401 на решту (крім session-probe); порожній ADMIN_PASSWORD відхиляється; worker token без конфігурації fail-closed; session_secret враховує `SESSION_SECRET`; тестовий клієнт автентифікується Basic.
- Issue #190 — Publish receipts: секрето-подібні значення у receipts, error та url рекурсивно редагуються перед збереженням у CORE-state; publish task_id вилучається з pending-мапи лише після успішної валідації/обробки; retry використовує bounded backoff з `not_before`.
- Issue i.0.0.1.70 — Provider switch proof: heartbeat Worker зберігає executor-observed `provider_config` та `provider_config_at` як CORE-side доказ, що override дійшов до вузла.
- TTS failure recovery: `_handle_tts_failure` скидає `current_job`/`current_task`/`last_seen` Worker, як у voice worker loss recovery.
- `core/first_run.py`: `_secret_key` fail-closed на нечитабельний ключ; `ensure_secret_store` не підмінює нечитабельний encrypted store і мігрує legacy plaintext.
- `.github/workflows/ci.yml`: compileall включає директорію `lab`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.56
- Валідація audio contract зберігає ownership Worker при відмові; розширено Voice acceptance tests.
- Оновлено durable Telegram callback replay та відповідні regression tests.
- Посилено GPU media checks, HTTP tests і перевірки відсутніх поточних scene artifacts.

## ПРАВИЛЬНА НАЗВА: 0.0.2.55
- Issue i.0.0.1.60 — Create Backup: наскрізний Web→CORE /api/system/backups→Backup service smoke і sanitized errors; повні proxy endpoints для create/list/progress/restore/confirm; _internal_api та _sync_internal_api повертають безпечні помилки без URL/raw body/secrets.
- Issue i.0.0.1.61 — Text results: перевіряти deadline lease до приймання; `inflight_active` (не `inflight_has`) доводить lease liveness; відхиляємо result після deadline до watchdog sweep; збережені foreign/current-task/cancel/version guards; автоматизовані тести для expired-before-sweep, valid lease, late result after reclaim.
- Issue i.0.0.1.62 — Storyboard results: повна validation до мутації history/Job/cleanup/ack; missing title/description/hashtags/prompt_version/model, неправильні типи та invalid payload дають контрольовану відмову; збережені version/foreign/cancel/duplicate guards; actual API regression з pending/approved history.
- Issue i.0.0.1.63 — Text recovery: завершити revision і bounded retry lifecycle; скидати attempt лише для нового запиту/revision; retry тієї самої revision вичерпує бюджет; зберігати поточну revision через regeneration/retry/heartbeat-loss/restart; heartbeat/lease-loss, dead-letter/cancel/restart proof.
- Issue i.0.0.1.64 — Text Worker: завершити readiness/model і recovery API acceptance; розширено media_harness для Text-specific readiness/model routing та retry/cancel/restart rows; actual QUEUED→claim→execution→verified artifact→revision/approval; підміна тільки inference transport, не orchestration; reuse #161–#163 ownership.

## ПРАВИЛЬНА НАЗВА: 0.0.2.54
- Issue #150-153 — Core rollout coordinator та release contract validation:
- `scripts/core-rollout-coordinator.py` (new): Orchestrates one-node-at-a-time rolling updates with canary promotion, health gates, automatic rollback on timeout or failure; supports workers-first, core-first, custom order.
- `core/release_identity.py` (new): Release identity & contract validation — deterministic VERSION/CHANGELOG/releases/<ver>.md/git tag consistency checks; used by CI gate and release qualification.
- `scripts/runtime-contract.py`, `scripts/qualify-release.py`, `scripts/build-runtime-bundle.py`: Hardened runtime bundle build, manifest, checksums, SBOM, digital signature; release gate waits for CI + Browser E2E green on exact SHA.
- `core/real_tests/`: Real-test runner with GitHub integration — runner, storage, github modules; artifact download, report upload, run monitoring; skip/allowlist logic for offline contexts.
- `tests/test_core_rollout_coordinator.py`, `tests/test_backfill_postgres.py`, `tests/test_backup_restore_durable.py`, `tests/test_apply_deployment_docker.py`: New acceptance tests for rollout coordinator, Postgres backfill, durable backup/restore, apply-deployment docker mode.
- `tests/test_real_tests.py`, `tests/test_issue_122_acceptance_report.py`: Real-test runner integration tests; issue-122 acceptance report script.
- `services/backup_service.py`: Enhanced backup/restore with durability guarantees, manifest tracking, S3-compatible support.
- `core/api/setup.py`, `core/app.py`, `core/persistent_data.py`: Setup wizard hardening, persistent data integrity, idempotent migrations.
- `web-v2/`: Setup wizard fixes, characters component updates, backup section enhancements, toast notifications.
- CI/CD: `.github/workflows/ci.yml`, `.github/workflows/release.yml` — release gate, contract validation, real-test runner integration.
- Dockerfile, config schemas, update-agent, apply-deployment, issue-122 report: Hardened deployment artifacts and validation scripts.

## ПРАВИЛЬНА НАЗВА: 0.0.2.53
- Оновлено ComfyUI Dockerfile, entrypoint і Compose; розширено перевірки runtime inventory у Worker.
- Оновлено CORE та regression tests video revisions і поточних scene artifacts.

## ПРАВИЛЬНА НАЗВА: 0.0.2.52
- Посилено перевірку медіа у Worker та розширено HTTP integration tests GPU: приймання результатів CORE, контракти й відхилення пошкоджених artifacts.
- Оновлено документацію MoneyPrinter runtime та regression tests submit/audio route.

## ПРАВИЛЬНА НАЗВА: 0.0.2.51
- Issue i.0.0.1.17 — Provider switch end-to-end: CORE → persisted overrides → Worker heartbeat → executor env → voice preview + effective config after restart; loopback TTS runtime proves the full config propagation path; executor config carries only allowlisted non-secrets; preview refuses switch that missed the executor.
- Issue i.0.0.1.5 — TTS voice/language/provider/model/speed catalog reconciliation: `/voices` endpoint returns languages, providers, speed range; `_available_languages()` derives supported languages from installed voice table; `_validate_language()` rejects unsupported pinned languages at synthesis time; SynthesisRequest accepts extra provider/model/language fields; dispatcher selects voice workers by full catalog readiness.
- Issue #124 — MoneyPrinterTurbo submit route self-test proves the whole §9.3 scene matrix (scene order, each approved duration, compose contract) on the downloaded artifact, not a single timestamp; route report carries full timeline with colours, order, aspect/fit/concat modes; gate refuses reorder/dropped/retimed scenes, mismatched clips, and missing compose fields.
- Security hardening: session secret validation (rejects forged sessions when secret unset), admin password guard (never mints session when ADMIN_PASSWORD unset), constant-time admin credential comparison.
- System state: added `UNAVAILABLE` mode; `resource_management` operation added to NORMAL/MAINTENANCE; policy service maps unknown states to UNAVAILABLE and handles API errors as UNAVAILABLE.
- Web UI: PolicyService adds UNAVAILABLE system mode, expanded mutation blocks for UNAVAILABLE, new resource operations (create/delete workflow/channel/brand/character, backup/restore, secret ops).

## ПРАВИЛЬНА НАЗВА: 0.0.2.50
- Issue #116 (i.0.0.1.16) — Models: виправити terminal status і cancellation model pull:
- `core/pull_executor.py`: Локальний pull (`_pull_model`) — додано timeout (300s total, 10s connect), NDJSON error event негайно викликає `fail_operation` замість `advance_operation`; cancellation викликає `cancel_operation` для durable CANCELLED; після EOF перевіряється `error_received` — якщо error був, операція стає FAILED.
- `core/pull_executor.py`: Node pull path (`ingest_model_progress`) — додано thread-safe `_OPERATION_ERROR_STATE` для відстеження error стану на операцію; COMPLETED від node перевіряє prior error і стає FAILED, якщо error був; FAILED/error в progress позначає error state; CANCELLED очищує error state.
- `worker/service.py`: Worker-side pull (`_run_model_command`) — додано timeout (300s total, 10s connect) для запобігання stalled streams.
- `tests/test_model_lifecycle.py`, `tests/test_worker_model_commands.py`: Перевірено stream error event FAILED, cancellation зупиняє pull, reconciliation orphaned local pull.
- `tests/test_core_generation_gate.py`: Усі тести проходять (CORE Generation Gate).

## ПРАВИЛЬНА НАЗВА: 0.0.2.49
- Issue #115 (i.0.0.1.15) — Синхронізація Form і JSON у редакторі workflow:
- `web-v2/src/app/workflows/workflows.component.ts`: Вкладка «Форма» тепер показує значення з поточного JSON (`syncFormFromContent`) — при відкритті редактора, зміні JSON і переході на вкладку Form `current_value` береться з `editorForm.content`, а не зі застарілої серверної схеми; для нового workflow форма будується з JSON (`deriveEditableInputs`).
- `web-v2/src/app/workflows/workflows.component.ts`: `updateJsonFromForm` оновлює лише змінене поле (`(change)` передає конкретний елемент), тож редагування одного поля не повертає старі значення інших; невалідний JSON не скидає форму.
- Усунуто блокер release gate: Browser E2E `test_workflows_edit_save_reload_persists_changes` знову проходить; усі 9 workflow-тестів Browser E2E — pass.

## ПРАВИЛЬНА НАЗВА: 0.0.2.48
- Issue #105 (i.0.0.1.5) — Надійність TTS та voice catalog:
- `core/api/job_helpers.py`: Окремий per-scene бюджет TTS-спроб (`TTS_MAX_RETRIES`) з обмеженим експоненційним backoff (`TTS_RETRY_BACKOFF_BASE`/`TTS_RETRY_BACKOFF_CAP`) через `not_before`; бюджет фіксується в Job на момент dispatch, витримує restart CORE та скидається при resume/retry; вичерпання бюджету завершує TTS-стадію як FAILED і переводить сцену в dead-letter.
- `core/dispatcher.py`: Fail-closed перевірка `_voice_ready` — декларований, але порожній voice catalog більше не вважається «приймає будь-що»; враховано вимір language.
- `services/tts_service.py`: Додано endpoint `/voices` з фактичним переліком встановлених голосів espeak-ng; `/synthesize` відхиляє непідтримуваний голос.
- `core/api/tasks.py`, `core/models.py`, `worker/service.py`: Збережено `voice_catalog` у claim/heartbeat; додано поля Job `tts_attempts` та `tts_max_retries`.
- `tests/test_voice_pipeline.py`, `tests/test_tts_service.py`: Розширено тести TTS-бюджету, backoff, втрати worker та voice catalog.
- Issue #107 (var.0.0.1.7) — Автономна лабораторія розробки:
- `lab/` (new): Ізольований policy gate, audit trail, бюджет, GPU-lease, workspace, governance та CLI/API лабораторії.
- `scripts/lab-orchestrator.py`, `deploy/lab/`, `installer/vertep-lab.service`, `installer/vertep-lab.timer`, `docs/lab.md` (new): Оркестратор, deployment та systemd-юніти лабораторії.
- `tests/test_lab_*.py` (new): Тести policy, бюджету, governor, оркестратора, workspace, lease, deployment, governance та reporter.
- `scripts/release.py`: Додано `lab` до переліку директорій `compileall` у `prepare_release`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.47
- Issue #103 (i.0.0.1.3) — Text tasks recovery and end-to-end acceptance:
  - `core/storyboard.py`: Fix storyboard_attempt reset — only on regenerate (existing storyboards), not on retry.
  - `core/api/job_helpers.py`: Add SCRIPT_QUEUED status update in _enqueue_script_task for proper script task tracking.
  - `core/api/jobs.py`: Fix local_fallback_allowed() call syntax.
  - `core/local_fallback.py` (new): Local fallback gate requires BOTH LOCAL_WORKER_FALLBACK=true AND VERTEP_DEMO=true.
  - `tests/test_api.py`: Fix storyboard retry/regenerate tests, restore original StoryboardService.queue for claim tests, add _create_job_in_store helper.
  - `tests/test_core_isolation_104.py` (new): Tests for local fallback guard — disabled by default, fallback alone insufficient, demo alone insufficient, explicit dev+demo enables, raises outside demo.
- Tests: 94 passed across test_api.py, test_storyboard.py, test_features.py; 150 passed in test_assembly_worker_route.py; 19 passed in test_publish_task_helpers.py; 15 passed in test_gpu_http_pipeline.py; 18 passed in test_voice_acceptance.py; 13 passed in test_full_media_harness.py.

## ПРАВИЛЬНА НАЗВА: 0.0.2.46
- Виправлено `tests/test_queue_redis_contract.py::test_wiped_data_directory_starts_empty`: коректне видалення директорії `appendonlydir` Redis при очищенні тестової директорії даних (`shutil.rmtree` для директорій, `unlink` для файлів).

## ПРАВИЛЬНА НАЗВА: 0.0.2.45
- Виправлено маскування секретів у `core/logging_config.py`: прибрано обмежувальний negative lookahead для `bearer`, додано повне маскування `basic_auth` credentials; оновлено `tests/test_no_secrets_acceptance.py` — використання `monkeypatch.setenv` замість прямої зміни `os.environ` для ізоляції тестів.
- Реалізовано ідемпотентне звітування до GitHub у `core/real_tests/github.py`: `test_run_id` звітується лише один раз, одночасні спроби обробляються як skip; повна пагінація коментарів для виявлення маркерів на будь-якій сторінці.
- Розширено `TestRun` у `core/real_tests/models.py`: додано `prerequisites`, `progress`, `destructive_confirmation`, `confirmation_timestamp` для повного аудит-ланцюжка.
- `core/real_tests/storage.py`: ідемпотентний запис GitHub report з merge-логікою — retry об'єднує частково записані дані, не перезаписуючи результат.
- Додано Web UI для Real Tests: `web-v2/src/app/real-tests/real-tests.component.ts/.html/.css` — вкладки Сценарії/Історія, діалог підтвердження запуску (з destructive-попередженням), перегляд звіту з деталями перевірок, кнопка повторної відправки до GitHub.

## ПРАВИЛЬНА НАЗВА: 0.0.2.44
- Виправлено ланцюжок редагування та логування секретів у `core/logging_config.py`, `core/app.py`, `core/operations.py` та `adapters/telegram.py`; додано acceptance-скрипт `tests/test_no_secrets_acceptance.py` для перевірки відсутності ключів у логах, API-відповідях і Telegram payload.
- Оновлено real-test runner/issue gating у `core/real_tests/runner.py`, `core/real_tests/github.py` та `core/api/real_tests.py`; додано сценарії та історію запусків для UI/HTTP інтерфейсу.
- Посилено семантику rolling update та черги в `scripts/update-agent.py`, `core/queue.py`, `tests/test_rolling_update.py`, `tests/test_rolling_update_issue86.py` та `tests/test_queue_redis_contract.py`.
- Виправлено bootstrap wizard validation і security checks у `tests/test_bootstrap_wizard.py`, `tests/test_update_security.py` та `web-v2/src/app/setup/setup.component.ts`.
- Додано Web UI для real tests через `web-v2/src/app/core/api/real-tests.api.ts` і `web-v2/src/app/real-tests/real-tests.component.ts`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.43
- Issue #90 — Storyboard approval gate & history regeneration:
  - `core/storyboard.py`, `core/api/storyboards.py`: `expected_image_version` gate блокує missing/mismatched/unapproved storyboard; новий метод `regenerate_from_history()` та endpoint `POST /api/jobs/{job_id}/storyboards/regenerate-from-history` для Browser/backend history selection, revision/regenerate з будь-якої історичної версії.
  - `tests/test_storyboard.py`: Тести для негативних шляхів approval gate та history-based regeneration flow.
- Issue #91 — Legacy persistence migration & PostgreSQL backfill:
  - `scripts/apply-deployment.py`: Інтегровано `ensure_persistent_user_data_legacy_migration()` в restore path та successful apply path.
  - `db/010_persistent_user_data_backfill.backfill.py`: Disposable backfill jobs з реальними psycopg записами (не mocked).
  - `tests/test_persistent_user_data.py`, `tests/test_backfill.py`, `tests/test_apply_deployment.py`: Повне тестове покриття.
- Issue #92 — Backup/restore safety:
  - `services/backup_service.py`: Mandatory dump inventory (pg_dump/redis-cli returncode=0 без файлу → error); exact snapshot з preservацією empty source root; configurable `BACKUP_REDIS_DUMP_PATH`; safe restore state з concurrent-write exclusion.
  - `tests/test_backup_read_only.py`, `tests/test_role_services.py`: Backup integration tests оновлено.
- Issue #95 — Real test runner fixes:
  - `core/real_tests/scenarios.py`: Zero-argument `core_api` adapter виправлено (повертає "not-applicable" коли CORE_ADDRESS не налаштовано).
  - `core/real_tests/github.py`, `core/real_tests/runner.py`: Independent deployment identity через `_deployment_sha()`/`_deployment_version()` (без VERSION/unknown fallback); full mandatory check set validation для auto-close в `can_close_issue()`.
  - `tests/test_real_tests.py`: 8 нових тестів для Issue #95 acceptance.

## ПРАВИЛЬНА НАЗВА: 0.0.2.42
- Issue #122 P0-P12 — MoneyPrinterTurbo integration as opt-in VideoEngine (Native default):
  - `adapters/providers/video_engines.py`: NativeVertepEngine, MoneyPrinterEngine, ShortGPTEngine implementing VideoEngine interface; engine selection persists, survives restart, Worker reports effective engine.
  - `adapters/providers/runtime_manifest.py`, `scripts/moneyprinter-runtime-check.py`: P2 pinned runtime verification — inventory with dependency digests, SBOM, image digest, bridge/API version constants; gateway refuses drift.
  - `services/moneyprinter_service.py`: Wrapper around pinned MPT runtime (§9.2) with `/health`, `/runtime`, `/self-test` gates; loopback-only upstream, mandatory non-empty `x-api-key`, voice staging via content-addressed marker before upstream POST (P3 race mitigation), durable submit key with reconciliation (P6), fenced abort on staging failure.
  - `core/api/job_helpers.py`, `core/pipeline.py`: Assembly task dispatch via Worker; engine/config snapshot in Job/attempt; approved inputs delivered to Worker with ownership/checksum; Publisher remains sole publication boundary.
  - `tests/test_video_engines.py`, `tests/test_moneyprinter_runtime.py`, `tests/test_assembly_worker_route.py`: Full test matrix for contract, media, integration, recovery, security, configuration, delivery (§6); 387 tests pass.
  - `scripts/issue-122-acceptance-report.py`, `scripts/issue-122-retirement-trace.py`: P10 traceable §6 acceptance report (JSON+MD) and P12 retirement trace (117 rows, 0 retire, 0 blocked).
- Monitoring/observability improvements:
  - `core/logging_config.py`, `core/api/observability.py`: Structured JSON logs, log rotation, OpenTelemetry-ready metrics endpoints.
  - `monitoring/prometheus.yml`, `monitoring/alerts.yml`: Updated scrape configs, alert rules for job queue, GPU, node health.
  - `config/node_roles.json`: Monitoring role services/capabilities clarified.
  - `tests/test_monitoring.py`, `tests/test_monitoring_api.py`: Monitoring role and API tests.
- Rolling update & lease hardening:
  - `core/rolling_update.py`, `core/update_lease.py`, `scripts/update-agent.py`: Canary promotion, one-node-at-a-time, lease fencing, automatic rollback on health check failure.
  - `scripts/qualify-release.py`, `scripts/update-runtime-env.py`: Release qualification gates, runtime env management.
  - `tests/test_rolling_update_issue86.py`, `tests/test_queue_semantics.py`: Rolling update and queue semantics tests.
- Media pipeline & acceptance:
  - `scripts/media-acceptance-report.py`, `tests/test_media_acceptance_report.py`: Media acceptance reporting with decoded fixture validation, scene order/duration/aspect/preset/audio/SRT/BGM/watermark matrix.
  - `tests/test_full_media_harness.py`, `tests/media_harness.py`: Refactored media harness (removed `test_full_media_e2e.py`).
  - `tests/test_secret_redaction.py`, `tests/test_security_check.py`: Secret redaction and security validation tests.
- Worker & infrastructure:
  - `worker/service.py`: Worker registration flow, heartbeat, capability reporting fixes.
  - `bootstrap.sh`, `deploy/docker-compose.yml`: Bootstrap installer and compose updates.
  - `web-v2/src/app/logs/logs.component.ts`, `web-v2/src/app/core/api/logs.api.ts`: Logs UI component.
  - `.github/workflows/ci.yml`, `.github/workflows/release.yml`: CI and release workflow updates.

## ПРАВИЛЬНА НАЗВА: 0.0.2.41
- `core/api/jobs.py`, `core/app.py`, `core/pipeline.py`: Issue #82 — atomic claim/release для video regeneration; lease займається перед dispatch і звільняється на кожному exit path, тому паралельні рендери не допускаються, а завершений рендер не блокує Job.
- `tests/test_video_regeneration_claim.py`, `tests/media_harness.py`: додано перевірку persistence-safe regeneration lease — успішний рендер звільняє claim, concurrent claim відхиляється, CORE restart звільняє stale claim, cancel під час рендеру не реєструє артефакт.
- `tests/test_full_media_harness.py`: оновлено harness під новий claim/release contract.
- `services/moneyprinter_service.py`: чистий Python radix-2 FFT з `0.0.2.39` замінено на `np.fft.rfft`/`rfftfreq` (лінивий імпорт у функції); обчислення RMS також перейшло на NumPy.
- `tests/test_moneyprinter_runtime.py`: тестові PCM-дані для перевірки озвучки знову використовують NumPy.
- Виправлено download URL self-test MoneyPrinter: прибрано зайвий префікс `tasks/`, який спричиняв HTTP 404 у CI.
- Виправлено media harness: запуск Telegram job, перевірку chat ownership, revision до схвалення відео, порядок аргументів генерації та перевірку SHA256 версій.
- Додано NumPy до загальних залежностей для перевірок частоти та RMS у CI й release tests.
- Уточнено документальну історію версій у CHANGELOG та нотатках 0.0.2.40 без зміни Git history.

## ПРАВИЛЬНА НАЗВА: 0.0.2.40
## ОРИГІНАЛЬНА НАЗВА: 0.0.2.39
- Виправлено шлях завантаження MPT output: `parse_output_reference()` прибирає початковий `tasks/`, щоб download endpoint отримував `{task_id}/{filename}`.
- Оновлено regression test нормалізації upstream output references.

## ПРАВИЛЬНА НАЗВА: 0.0.2.39
## ОРИГІНАЛЬНА НАЗВА: Fix CI failure: replace numpy-dependent spectrum analysis with pure-Python FFT
- Прибрано залежність перевірки частоти та RMS озвучки від NumPy: PCM s16 декодується через `array`, спектр обчислюється реалізацією radix-2 FFT на Python.
- Тестові PCM-дані для перевірки озвучки генеруються без NumPy.

## ПРАВИЛЬНА НАЗВА: 0.0.2.38
- `adapters/providers/base.py`: додано контракт `FIXED_SUBMIT_FIELDS` — увесь фіксований набір submit полів §9.4, а не лише ті, з яких можна запустити задачу. Pinned request model ігнорує невідомі ключі, тому перейменований або вилучений compose-поле (`video_fit_mode`, `video_concat_mode`, швидкість кліпу, кількість потоків) не ламало б submit: runtime тихо склав би рендер зі своїми дефолтами, а Vertep вважав би затверджений контракт виконаним. Тепер кожне поле, яке надсилає bridge, доводиться проти pinned schema, а readiness gate відмовляє runtime, який не довів їх усі (§9.4, §9.12).
- `services/moneyprinter_service.py`, `adapters/providers/video_engines.py`, `scripts/moneyprinter-runtime-check.py`: `check_submit_schema()`, `schema_compatible` і gate runtime перевіряють `FIXED_SUBMIT_FIELDS`; відмова називає повний перелік недоведених полів.
- `services/moneyprinter_service.py`: submit-route self-test більше не довіряє логу про озвучку — готовий рендер декодується штатним FFmpeg самого pinned pipeline, а домінантна частота й RMS натури порівнюються з затвердженим тоном 440 Гц (`PROBE_VOICE_TONE_AMPLITUDE`, допуск 10%, мінімальний RMS). Мовчання не відрізняло б затверджений голос від відсутнього, а TTS fallback все одно дав би «якийсь звук»; підміна тепер чутна в спектрі (§9.6).
- `services/moneyprinter_service.py`: геометрія probe-кліпу піднята до 486x864 (9:16) і перевіряється перед submit — pinned runtime відмовляє локальний матеріал з ребром меншим за 480px (допуск 10px) і валить задачу на стадії `materials`, тож такий probe не доводив нічого про маршрут (§9.12).
- `tests/test_assembly_worker_route.py`: маршрут assembly тепер доводиться окремим процесом worker'а і для неготового runtime (`not_ready`), і для спроби зі зміщеною конфігурацією — обидва докази додані до acceptance-звіту `scripts/issue-122-acceptance-report.py` разом із новими runtime-тестами схеми, геометрії probe й озвучки.

## ПРАВИЛЬНА НАЗВА: 0.0.2.37
- Виправлено `/self-test` wrapper'а pinned MoneyPrinterTurbo: сумісний клієнт `fastapi.testclient.TestClient` замість `httpx.ASGITransport`, який у зафіксованому `httpx==0.28.1` не піддається синхронному входу (`AttributeError: 'ASGITransport' object has no attribute '__enter__'`) і не обслуговує `async def` маршрути. Gate більше не падає на `media_pipeline_unavailable` і проходить реальні маршрути `upload`/`submit` (§9.12 P2).
- Бюджет `check_submit_route()` зменшено з 900 до 600 с: рендер, який не завершився, тепер повертає власну причину разом із gate, що виконувався, замість транспортного timeout на боці викликача.
- `proxy_submit()` доводить staged voice за контент-адресою **до** `_remember_submit()` і POST до upstream: відсутній або підмінений голос повертає `503` з `reason=voice_staging_failed` та `cause=upstream_voice_staging_unsupported`, тож рендер без затвердженої озвучки більше не створюється (§9.6 P3).
- `worker/role_executor.py`: база доставки approved-входів читає `CORE_ADDRESS` першим (саме цю змінну Worker реєструє і вимагає `docker-compose.worker.yml`), далі `CORE_URL`, `CORE_API_URL`, `VERTEP_CORE_URL`; на штатній конфігурації доставка більше не розчиняється в порожній рядок (§6 P3).
- `tests/test_assembly_worker_route.py`: додано доказ P5/P7 на окремому процесі — `execute_assembly` виконується в реальному дочірньому `python` з власним `JOB_ROOT`, `CORE_ADDRESS`, `NODE_NAME` і `NODE_API_TOKEN`, забирає всі approved-входи з CORE over HTTP, звіряє їхні digests і повертає валіданий контракт рендеру; окремий кейс доводить, що вузол відмовляє спробі зі зміщеною конфігурацією (`engine_snapshot_mismatch`) ще до завантаження будь-якого входу.
- `scripts/issue-122-acceptance-report.py`: `changed_paths` більше не втрачає перший символ шляху (`git status --porcelain` має два статусні символи, `strip()` зрізав їх разом із першою літерою); додано регресійний тест.
- `tests/test_full_media_e2e.py`: перший run-тест перейменовано на `test_first_run_to_ready`, а маршрут до `READY` відділено від покриття revision-циклів, яке мають спеціалізовані модулі `test_video_revision_*` і `test_video_regeneration_path`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.36
- `scripts/moneyprinter-runtime-check.py` більше не звітує лише `HTTP Error 503` про провалений gate pinned MoneyPrinterTurbo: відмова wrapper'а тепер розкриває його власний `reason`, `detail` і перелік уже пройдених перевірок, а лог контейнера друкується разом із причиною.
- Перевірка `/health` лишається retry-полінгом: fail-closed 503 під час старту runtime не вважається остаточною відмовою, тоді як `/runtime`, `/self-test` і `/sbom` завершуються одразу з розбірливою причиною.
- Час очікування `/self-test` тепер дорівнює бюджету gate (`--timeout`, мінімум 300s) замість фіксованих 120s: реальний submit → status → download маршрут уповільнює себе на рендері, і обрізання читання перетворювало б довгий gate на транспортний timeout без причини.

## ПРАВИЛЬНА НАЗВА: 0.0.2.35
- Виправлено Settings → Движок відео: повторне читання конфігурації після застосування більше не затирає адресу runtime, яку оператор встиг змінити поки запит був у польоті — форма більше не повертається мимо введеного значення (`choose()` порівнює адресу на момент запиту).
- Browser E2E `test_settings_video_engine_repoints_the_runtime_of_the_current_engine` тепер очікує завершення повторного читання конфігурації перед наступною зміною адреси, тому перевірка «повернення попередньої адреси знову робить Apply доступним» більше не залежить від порядку відповідей.

## ПРАВИЛЬНА НАЗВА: 0.0.2.34
- Виправлено `scripts/issue-122-acceptance-report.py`: задекларований тест, чий модуль у цьому середовищі взагалі не збирається (наприклад, Browser E2E без встановленого Playwright), більше не рахується пропущеним тестом критерію й не робить рядок `FAIL`. Такі випадки дають `NOT_RUN` із назвою файлу, який не вдалося зібрати, бо відсутній кейс не є ані PASS, ані дефектом коду (§6 Evidence).
- `tests/test_issue_122_acceptance_report.py` більше не вимагає, щоб `pytest --collect-only` бачив Browser-тести: коли модуль не збирається, доказом наявності є сам файл — тест має бути оголошений у ньому. Тимчасовий доказ відсутності і `NOT_RUN`/`FAIL` розрізнено окремими тестами.

## ПРАВИЛЬНА НАЗВА: 0.0.2.33
- Виправлено звіт про невідомий стан під час читання стану задачі у `adapters/providers/video_engines.py`: відповідь `404` більше не звітується як transient-помилка, а має власну причину `upstream_task_absent`, бо такий runtime нічого не тримає від спроби; транспортний збій (`timeout`/`connect error`) тепер має причину `upstream_unreachable`, а не `upstream_transient_failure` (§5, P6; `test_a_task_the_upstream_no_longer_knows_reports_absent`, `test_an_unreachable_upstream_is_unreachable_and_never_absent`).
- Додано `scripts/issue-122-acceptance-report.py` — єдиний трасований звіт P10 за матрицею §6: кожен критерій має власного owner-Issue й перелік тестів, `PASS` можливий лише коли середовище надає потрібне (container runtime / живий CORE з harness / авторизований стенд) **і** кожен задекларований тест зібрано, виконано й пройдено; `skipped`, `missing` і `FAIL` не зараховуються як виконання (§6 Evidence). Звіт пише SHA, dirty-відмітку, config revision, pinned upstream і bridge schema та завершується ненульовим кодом при `FAIL`.
- Browser-критерій звіту більше не стає `PASS`, коли `VERTEP_E2E_STATE_DIR` не адресує сховище стану запущеного CORE: без нього system-state перевірка мовчки пропускається, а пропуск не є доказом.
- Виправлено Browser E2E очікування для P8: після переведення `MoneyPrinterTurbo` на інший runtime повторне введення попередньої адреси — це знову зміна ефективної конфігурації, тому кнопка «Застосувати» лишається доступною, а не блокується як після першого застосування (`test_settings_video_engine_repoints_the_runtime_of_the_current_engine`).
- Додано `scripts/issue-122-retirement-trace.py` — простежка P12: читає канонічну таблицю перекриття #122, розбирає кожен рядок на ланцюг «критерій → заміна/власник → parity evidence → рішення» і показує, що жоден рядок не списуємо автоматично; остаточне рішення власника про old-list не підміняється скриптом (§8).
- Додано `tests/test_full_media_e2e.py` (#82): наскрізний First Run → Text Worker → storyboard → image/voice Worker → assembly → video approval через справжні чергу, claim і результат штатними шляхами CORE, з двома revision loops, перевіркою незмінності `video_versions`, cancel, restart recovery та idempotent regenerate.
- Додано `tests/test_full_media_harness.py` (#82): структурні контрольні точки медіаконвеєра — збереження Job після перезапуску CORE, чисті переходи під час failure/cancel/lease expiry, відхилення пізнього результату скасованого Job, дедуплікація версій рендеру, а також спільні smoke-перевірки backup/update і CI-звіту (SHA, конфігурація, цілісність артефактів).

## ПРАВИЛЬНА НАЗВА: 0.0.2.32
- Виправлено тихий fallback на Native: якщо оператор явно обрав зовнішній движок (`VERTEP_VIDEO_ENGINE=money-printer`/`shortgpt`), фабрика більше не підміняє його на `NativeVertepEngine` за відсутності endpoint — обраний рух відмовляється з причиною готовності, а не збирає відео движком, якого ніхто не вибирав (§9.12, `test_a_selected_external_engine_is_never_substituted_by_native`).
- `provider_matrix()` більше не показує `"native"` замість обраного зовнішнього движка: `backend`/`selected` відображають вибір, а `configured` чесно показує, що адреса ще не задана (`test_provider_matrix_video_engine`).
- `effective_engine_config()` більше не бреше про згоду вибору: `selected`, `effective` і `config_revision` описують один і той самий рух, а разбіжність видима як `agree: false` (P7).
- Read model рушів доповнено для Settings: назви `Vertep Native` і `MoneyPrinterTurbo`, обов'язкові несекретні поля кожного движка (`required_fields` — щоб заповнити движок ще до застосування), поточний стан системи і `change_allowed`, який дублює вже наявне правило `configuration` для `/api/settings`, а не створює друге.
- Endpoint руху можна задати разом із перемиканням через те саме збереження → застосування → перевірка → відкат; приймається лише bare origin без credentials, path, query і fragment (`test_a_switch_that_could_carry_a_secret_in_the_endpoint_is_refused`), невдале застосування відкатовує endpoint разом із вибором.
- Додано Settings → Движок відео: обидві назви, обраний і діючий рух, готовність із причиною, ревізія конфігурації, endpoint і стан токена, застосування, повернення до Vertep Native та блокування керування в забороненому стані системи; значення секретів і credentials ніколи не показуються.
- Додано browser E2E для P8: обидві назви, застосування з endpoint через справжню мутацію, відхилення з відкатом, повернення до Native, блокування за станом системи та видима розбіжність вибору.
- Екран «Движок відео» тепер питає той самий `PolicyService`, який застосовує API, тому переглядач бачить вимкнене керування (`update_settings`), а не лише помилку 403 після натискання (`test_real_backend_viewer_cannot_change_the_video_engine`).
- Додано browser E2E P8 без моків: рух на екрані дорівнює руху процесу й не змінюється після перезавантаження сторінки, відмова застосування лишає рух і ревізію незмінними, переглядач і заборонений стан системи не дають перемкнути рух.
- Media proof у self-test gate більше не обмежується «файл існує»: `check_media_pipeline()` збирає три pre-cut сцени через pinned `combine_videos` і вимірює колір у момент кожної сцени, тому доведено порядок, тривалості сцен і відповідність зображенню Job (§9.3 рядки 2–4 та 8); gate відхиляє переставлення, брехливий колір, кадр поза таймлайном і втрату aspect/fit mode.
- Media proof у compose доведено, що `moneyprinter` лишається необов'язковим: без профілю жоден сервіс не залежить від нього і не монтує його сховище, тому платформа піднімається на Vertep Native.
- Виправлено `docs/moneyprinter-runtime.md`: застарілий «блокер піну» описував voice staging як неможливий, хоча wrapper доставляє схвалений голос content-addressed через `POST /api/v1/voice` і `_stage_task_voice()` (§9.3 рядок 5).
- Доведено P9 для зовнішнього руху: рендер, який повернув Worker, зупиняється на `VIDEO_PENDING_APPROVAL` і не може бути опублікований без ревʼю; публікація формує delivery contract лише для поточного approved video version, тому застарілий v1 не потрапляє до Publisher (`test_an_external_render_cannot_be_published_before_approval`, `test_only_the_current_approved_artifact_is_publishable`).
- Доведено P9 для revision: дві revision loops зберігають усі прийняті рендери незмінними (окремі файли, хеші, історія `video_versions`), approval привʼязаний до переглянутої версії, тому stale/duplicate approval відхиляється, а стара версія не успадковує approval нової (`test_two_revision_loops_keep_every_accepted_version_immutable`, `test_a_stale_or_duplicate_approval_cannot_accept_a_superseded_version`).
- Виправлено fencing у `core/api/tasks.py`: застаріла assembly-attempt після revision лишалася в lease, тож Worker витрачав другий upstream render, результат якого потім відхилявся; тепер орендується лише поточна спроба (`job.assembly_task_id`), а застаріла списується з черги (`test_a_superseded_attempt_is_not_offered_to_a_worker`, P5/P6/P9).
- Доведено P9: пізній результат застарілої спроби відхиляється і не перезаписує вже прийнятий артефакт (`test_a_late_result_of_a_superseded_attempt_cannot_overwrite_the_accepted_version`).
- Доведено P4/§9.6 «без власних TTS/LLM/publication»: наскрізний wrapper-флоу (staging голосу → multipart сцени → submit схваленого скрипта → poll за submit key) виконується проти upstream, який записує кожен запит, і жоден маршрут генерації чи публікації піненого рушія не використовується (`test_wrapper_never_asks_the_pinned_runtime_to_generate_or_publish`).

## ПРАВИЛЬНА НАЗВА: 0.0.2.31
- Виправлено `verify_config_auto_upload` у `scripts/moneyprinter-runtime-check.py`: перевірка вважала перемикачем публікації будь-який ключ `upload_post_*` і відхиляла заблоковані ним мітки видимості акаунта (`upload_post_youtube_privacy_status = "private"`); тепер перевіряються лише налаштування, здатні щось опублікувати (enable, credentials, platforms), і gate вимагає присутності всіх чотирьох ключів поверхні (`test_runtime_check_refuses_every_way_the_runtime_could_publish`).

## ПРАВИЛЬНА НАЗВА: 0.0.2.30
- Виправлено `scripts/moneyprinter-runtime-check.py`: readiness gate вимагав `media_pipeline`, якого `/health` ніколи не публікує, через що здоровий образ відхилявся; доведення медіафайлу лишається в self-test gate, а список ключів, які читає gate, оголошено константою `HEALTH_GATE_KEYS`.
- Виправлено читання медіадоказу у self-test gate: wrapper публікує `bytes` і `duration_seconds`, gate читав неіснуючий `produced_bytes`; тепер перевіряються реальні байти та тривалість (`test_runtime_check_reads_only_keys_the_wrapper_health_actually_publishes`).

## ПРАВИЛЬНА НАЗВА: 0.0.2.29
- Виправлено `scripts/moneyprinter-runtime-check.py`: скрипт запускається як `python scripts/moneyprinter-runtime-check.py`, тому в `sys.path` опинявся `scripts/`, а не корінь репозиторію, і gate падав з `No module named 'adapters'` при імпорті контракту (те саме стосувалося `verify_runtime`); додано bootstrap `sys.path` як в інших скриптах репозиторію.
- Додано `test_runtime_check_reads_the_contract_when_run_as_a_script`, який запускає gate так само, як CI, і перевірено, що без bootstrap тест падає.

## ПРАВИЛЬНА НАЗВА: 0.0.2.28
- Виправлено контракт submit у `adapters/providers/base.py`: `REQUIRED_SUBMIT_FIELDS` не містив `video_script`, `video_materials` і `custom_audio_file`, хоча саме їх надсилає bridge (§9.3), тому schema-proof був слабшим за реальний submit.
- `scripts/moneyprinter-runtime-check.py` більше не тримає власну копію очікуваних полів: gate вимагає доведення всього `REQUIRED_SUBMIT_FIELDS`, тому відсутність script, staged materials або approved voice у pinned upstream відтепер відхиляє образ (`test_runtime_check_refuses_a_runtime_that_dropped_a_script_or_voice_field`).
- `services/moneyprinter_service.py`: доведення схеми описує поля, успадковані від `VideoParams`, і більше не падає на `Optional[...]`-аннотаціях без `__name__` (`_annotation_name`).
- `tests/test_video_engines.py`: «готовий» `/health`-звіт будується з контракту, а не з ручного списку полів.

## ПРАВИЛЬНА НАЗВА: 0.0.2.27
- Виправлено `scripts/moneyprinter-runtime-check.py`: тимчасовий каталог із runtime API key створювався `mkdtemp` (права `0700`), тому не-`root` uid образу не міг прочитати bind mount і `entrypoint.sh` завершувався ще до прослуховування порту (`No public port '8098' published`); каталог робиться прохідним, а ефемерний ключ — читабельним (`test_runtime_check_leaves_the_mounted_key_readable_for_the_image_user`).
- Перевірка pinned runtime тепер друкує стан контейнера та його лог перед видаленням, щоб падіння зберігало власний доказ (`test_runtime_check_reports_the_container_log_before_it_is_discarded`).

## ПРАВИЛЬНА НАЗВА: 0.0.2.26
- Виправлено `scripts/moneyprinter-runtime-check.py`: інформаційне читання registry digest більше не завершує перевірку на порожньому `RepoDigests` (`{{index .RepoDigests 0}}` змушує daemon повернути `slice index out of range`, тож перевірка падала до першого запиту до runtime); список читається як JSON (`test_runtime_check_reads_an_empty_repo_digest_list_without_failing`).

## ПРАВИЛЬНА НАЗВА: 0.0.2.25
- Виправлено `docker/moneyprinter/Dockerfile`: образ копіював лише `adapters` і `services`, але `adapters.providers` імпортує `publishers.transport`, тому збірка CI падала на `No module named 'publishers'`; до образу додано `publishers`.
- Додано `test_the_image_copies_every_package_the_wrapper_imports`: обхід реального графу імпортів entrypoint-ів wrapper-а (з урахуванням `__init__.py` та відносних імпортів, без імпортів усередині функцій) вимагає, щоб образ копіював кожен потрібний пакет; перевірено, що без `COPY publishers` тест падає.

## ПРАВИЛЬНА НАЗВА: 0.0.2.24
- Виправлено `docker/moneyprinter/Dockerfile`: завантаження pinned tarball мало неіснуючий параметр curl `--timeout` (CI: `curl: option --timeout: is unknown`), тепер `--connect-timeout` і `--max-time`; вимогу фіксує `test_dockerfile_bounded_transfer_uses_real_curl_options`.
- Виправлено `scripts/moneyprinter-runtime-check.py`: локально збудований образ не має `RepoDigests`, тому перевірка завершувалася відмовою `no immutable repository digest` ще до першого запиту до runtime — ідентифікатором розгорнутого образу тепер є content digest (`ImageId`) з перевіркою форми `sha256:<64 hex>`, а `RepoDigests` лишається інформаційним (`test_runtime_check_identifies_a_locally_built_image_by_its_content_digest`).
- Виправлено монтування ключа в `scripts/moneyprinter-runtime-check.py`: bind key-файлу на шлях, який entrypoint читає як каталог (`/run/vertep-runtime-check/api_key`), робив цей шлях файлом і runtime не стартував; тепер монтується каталог із ключем (`test_runtime_check_mounts_the_api_key_directory_the_entrypoint_reads`).

## ПРАВИЛЬНА НАЗВА: 0.0.2.23
- Виправлено `tests/test_node_registry.py::test_registration_token_is_one_time_and_issues_bound_credentials`: перевірка фільтрації capabilities більше не залежить від знімка каталогу ролей. Capability `video_generation`, якої раніше не мала роль `gpu`, тепер оголошена для assembly-диспетчеризації, тому тест довів фільтр capability поза будь-якою роллю (`quantum_ray_tracing`).
- Перевірено на CI-профілі: `openssl` у PATH відкриває 14 тестів `tests/test_node_registry.py`, які локально пропускалися, тому зміну `config/node_roles.json` не було видно до CI; повний прогін без browser E2E з `openssl` — 1474 passed.

## ПРАВИЛЬНА НАЗВА: 0.0.2.22
- Виправлено `scripts/release.py`: версійний коміт більше не відкидає файли, які створює сам реліз (`git add -u` → `git add -A`), і відмовляється створювати порожній коміт. Коміт `0.0.2.21` вийшов без `services/moneyprinter_service.py`, `core/engine_config.py`, `scripts/moneyprinter-runtime-check.py`, runtime-файлів MoneyPrinterTurbo та трьох нових тестових модулів, тож compose, CI й `qualify-release.py` посилалися на відсутні файли.
- Додано `services/moneyprinter_service.py`: wrapper ізольованого runtime з `/health`, `/runtime`, `/sbom`, `/self-test`, `POST /api/v1/video_materials`, `POST /api/v1/videos`, `GET|DELETE /api/v1/videos/{submit_key}` (durable submit record, reconciliation, abort), `GET|DELETE /api/v1/tasks/{task_id}` і `GET /api/v1/download/{file_path}`; матеріали доставляються multipart-конвертом із полем `data.file` у task-scoped каталог attempt-а, імпорт перевіряє checksum, розмір, media-контракт і доступність файлу.
- Додано `core/engine_config.py` — ефективна конфігурація VideoEngine (`selected`/`effective`/`config_revision`/`agree`, endpoint identity без credentials, посилання на secret, probe реального executor-а) та `GET /api/settings/video-engine`.
- Додано opt-in runtime MoneyPrinterTurbo: `docker/moneyprinter/config.lock.toml`, `entrypoint.sh`, `requirements.lock`; будь-який drift конфігурації або inventory зупиняє контейнер, публікація upstream вимкнена, ключ генерується в `bootstrap.sh`.
- Додано `scripts/moneyprinter-runtime-check.py` — єдина перевірка, що реально збирає й запускає pinned-образ; крок CI зберігає її докази як artifact.
- Додано тести `tests/test_assembly_worker_route.py`, `tests/test_engine_configuration.py`, `tests/test_moneyprinter_runtime.py`, а в `tests/test_release.py` — регресію `test_release_commit_contains_files_that_this_release_creates` та виправлення `test_release_commit_is_complete_and_ci_never_commits_to_main`.
- Додано `docs/moneyprinter-runtime.md`; `.gitignore` фіксує локальні артефакти інструментів релізу (`qualification.json`, `moneyprinter-runtime-evidence/`).

## ПРАВИЛЬНА НАЗВА: 0.0.2.21
- Issue #122 P3: `services/moneyprinter_service.py` реалізує wrapper ізольованого runtime з маршрутами `/health`, `/runtime`, `/sbom`, `/self-test`, `POST /api/v1/video_materials`, `POST /api/v1/videos`, `GET|DELETE /api/v1/videos/{submit_key}` (durable submit record, reconciliation і abort), `GET|DELETE /api/v1/tasks/{task_id}` та `GET /api/v1/download/{file_path}`; матеріали доставляються multipart-конвертом із реальним полем `data.file` у task-scoped каталог attempt-а.
- Verified import артефакту звіряє checksum, розмір, media-контракт і доступність файлу; додані негативні кейси (порожній, недекодований, нечитабельний download, обмежені retry) та приймання іншого root.
- Voice staging на pinned upstream неможливий (`resolve_custom_audio_file` приймає лише task-каталог, а `POST /api/v1/audio` запускає власний TTS), тому render fail-closed відхиляється з `upstream_voice_staging_unsupported` до будь-якого upload чи submit; підміна TTS заборонена.
- Issue #122 P2: додано `docker/moneyprinter/Dockerfile`, `config.lock.toml`, `entrypoint.sh` і `requirements.lock`; будь-який drift конфігурації або inventory зупиняє контейнер, опублікування upstream вимкнено.
- `deploy/docker-compose.yml`: opt-in профіль `moneyprinter` без опублікованих портів і secret `moneyprinter_api_key`; Worker отримує спільний `JOB_ROOT=/data/storage/jobs`; `bootstrap.sh` генерує ключ і не ламається, якщо образ відсутній у manifest.
- `scripts/qualify-release.py`: `moneyprinter` у `REQUIRED_IMAGES` і release matrix, arm64-виняток, заборона потрапляння опціонного runtime у будь-яку роль.
- Issue #122 P5/P6: зовнішній VideoEngine більше не виконується в CORE — `core/pipeline.py` будує `assembly_plan` іdispatchить задачу на Worker із capability `video_assembly` (`core/dispatcher.py`, `config/node_roles.json`); CORE лише планує, приймає й імпортує перевірений результат.
- Матеріали поза каталогом Job копіюються у content-addressed staging `.assembly-staging` і очищаються після прийнятого імпорту, скасування та термінального `FAILED`; restart-відтворення зберігає staging і той самий submit key.
- Реалізовано claim/renew/fencing assembly-задачі, відкидання пізніх і чужих результатів, retry з тим самим submit key для незмінних входів і новий ключ для змінених затверджених входів, а також скасування attempt-а.
- `worker/role_executor.py`: `execute_assembly` з перевіркою шляхів відносно Job, перевіркою version contract, рендером у `.part` і перевірним артефактом; `worker/service.py` передає скасування за `submit_key`; `core/queue.py` додано read-only `TaskQueue.find`.
- `adapters/providers/base.py`: контракт `AssemblyProvider.pre_cut`/`apply_post_step`, `BRIDGE_VERSION`, `REQUIRED_SUBMIT_FIELDS`, стабільні коди відмов readiness і `VideoEngine.cancel(..., submit_key=...)`; `adapters/ffmpeg.py` реалізує контрольовані pre-cut і post-step.
- Issue #122 P7: додано `core/engine_config.py` — знімок `selected`/`effective`/`config_revision`/`agree`, endpoint identity без credentials, посилання на secret замість значення і probe реального executor-а; `core/provider_switch.py` приймає зовнішній рушій лише після перевірки runtime і відкатує вибір при неготовності; `GET /api/settings/video-engine` показує стан у Web UI.
- Snapshot assembly-спроби описує саме той engine, якому attempt передано, і для зовнішнього рушія несе лише `endpoint_reference` та `secret_reference`; `tests/test_engine_configuration.py` і 17 тестів `tests/test_assembly_worker_route.py` фіксують контракт.
- `tests/test_core_generation_gate.py`: allowlist документованих винятків тепер ідентифікується за call site, а не за номером рядка, тож незмінна правка выше виклику більше не створює хибний збій; перевірено, що реальна регресія в `core/` і далі падає.
- Додано `scripts/moneyprinter-runtime-check.py`, крок CI з перевіркою pinned-образу і завантаженням доказів як artifact; документація `docs/moneyprinter-runtime.md` і `docs/providers.md`.
- Виправлено `finalize_job`: відновлено повний Native-хвост статусів і сповіщлень, а `effective_engine_id` визначає рушій за рядковим ідентифікатором, тож mock-об'єкт більше не вводить CORE в зовнішню гілку.

## ПРАВИЛЬНА НАЗВА: 0.0.2.20
- Виправлено `tests/test_node_registry.py::test_reenrolling_a_known_node_revokes_its_previous_certificate`: порівняння serial з CRL тепер нормалізує провідні нулі, як це робить `core/node_registry.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.19
- Issue #122 P1: додано versioned bridge contract для зовнішнього VideoEngine (`BRIDGE_SCHEMA_VERSION`, `BridgeContractError` з кодом відмови) у `adapters/providers/base.py`.
- `adapters/providers/video_engines.py`: `BridgeContractProfile` та `MONEY_PRINTER_CONTRACT` (pin `harry0703/MoneyPrinterTurbo@2e1b3039`) з повною матрицею mandatory inputs, 20 кодів `pre_dispatch_rejections`, `capabilities()` як instance-метод, `validate_contract()`, `build_upstream_request()`, `map_upstream_status()`, `parse_output_reference()`.
- Перевірка до submit: розміри зображень (PNG/JPEG/BMP/WebP/PPM), читабельність контейнера відео, звірка тривалості з voice WAV, перевірка доступності output-шляху; відмова без жодного HTTP-запиту.
- Issue #122 P2: додано `docker/moneyprinter/Dockerfile` з pinned `MPT_COMMIT` і записом `runtime-inventory.json` (commit + dependency inventory).
- Додано `adapters/providers/runtime_manifest.py`: `load_manifest`, `compute_digest`, `verify`, `generate_sbom` для контролю runtime drift.
- `MoneyPrinterEngine`: upload матеріалів у `POST /api/v1/video_materials` з фіксацією SHA256, `health_check()` для readiness та snapshot-верифікації.
- Виправлено parity-тест `test_engine_parity_native_vs_external_on_same_job` та матеріал-контракт upload під схему `video_materials` (`provider`/`url`/`duration`).
- Виправлено `StoryboardService.generate()`, який викликається з `core/app.py` (регенерація storyboard з Telegram) і був відсутній.

## ПРАВИЛЬНА НАЗВА: 0.0.2.18
- Виправлено вхід через Web UI: `AdminAuthMiddleware` більше не повертає `WWW-Authenticate: Basic` для `/api/session`, що відкривало другий нативний діалог браузера поверх форми Angular.
- Посилено контракт сесії: 401 без `WWW-Authenticate` та з `X-Content-Type-Options: nosniff` (`tests/test_backend_contracts.py`).
- `/api/security/check` показує реальний обсяг сертифіката (`subjectAltName`, `san_count`); сертифікат лише з CN отримує remediation про hostname verification.
- `RemoteVideoEngine`: валідація `schema_version`/`aspect_ratio`, `capabilities()` для MoneyPrinterTurbo (pin 2e1b3039), атомарний запис артефакту, стійкий polling (до 5 transient помилок).
- `ir`-приймання fail-closed (Issue #95): `commit_sha` лише повний SHA (без `VERSION`/`unknown`), звірка з незалежним SHA/версією деплою, повне покриття mandatory checks; `core_api` probe `not-applicable` без `CORE_ADDRESS`.
- Додано контракт життєвого циклу secret-store (`tests/test_secret_store_lifecycle.py`): ротація, відкат, fail-closed без passphrase, concurrency.
- Видалено тимчасові `docker-compose.mpt.yml` та `web-v2/repro-login.mjs`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.17
- Додано очікування gate перед релізом: `scripts/check-release-gate.py` підтримує `--wait-timeout` та `--wait-interval` і опитує GitHub API, доки CI та Browser E2E не завершаться для точного SHA; `scripts/release.py` додано `wait_for_gates()` і параметр `--gate-timeout`, щоб не запускати release workflow до завершення CI та Browser E2E.
- У `.github/workflows/release.yml` крок `release-gate` очікує завершення CI та Browser E2E (`--wait-timeout 4800 --wait-interval 30`) з підвищеним `timeout-minutes`.
- Додано тести `tests/test_watchdog_host.py` та 12 тестів очікування gate у `tests/test_release.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.16
- Виправлено `scripts/apply-deployment.py`: невдалий `deployment-request.json` переміщується у `config/deployment-failed/` замість повторного спрацювання PathExists, який безкінечно застосовував і відкатував той самий runtime; новий запит, поданий під час спроби, зберігається.
- У `scripts/apply-deployment.py` інвентаризація Compose виконується з `--all`, щоб враховувати завершені контейнери на кшталт міграції.
- Виправлено `scripts/watchdog.py`: host-сторож читає `status.json` без імпорту `core.first_run` і з повагою до `VERTEP_ROOT` та `UPDATE_STATE_DIR`.
- У `bootstrap.sh` фонові тригери `vertep-update`, `vertep-deployment` і `vertep-watchdog` зупиняються перед зміною встановленого релізу, активні виконувачі блокують bootstrap, а запуск відкладається до моменту після фіксації перевіреного runtime-інвентарю.
- У `AGENTS.md` додано розділ 0 з правилами стислої відповіді агентів.
- Додано тести `tests/test_watchdog_host.py` та розширено `tests/test_apply_deployment.py` і `tests/test_update_security.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.15
- Виправлено збірку ComfyUI Docker image: `COMFYUI_VERSION` змінено з неіснуючого `v0.34.0` на `v0.38.0` у `docker/comfyui-nvidia/Dockerfile` та `docker/comfyui-amd/Dockerfile`.
- Виправлено клонування ComfyUI-VideoHelperSuite у `docker/comfyui-nvidia/Dockerfile`: оскільки репо не має тегів, змінено `VHS_VERSION` з `1.0.4` на `main` та прибрано префікс `v` у `--branch`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.14
- Частково виконано i.0.0.0.77 (#77): узгоджено Workflow Form+JSON із API, додано серверну валідацію незбереженого workflow, відображення залежностей Character+Job і structured 409; виправлено перетворення типів полів та закриття редактора після збереження.
- У межах часткових робіт i.0.0.0.78 (#78) та i.0.0.0.83 (#83) додано перевірку налаштованого inventory ComfyUI, workflow і моделей за версіями та SHA256, persistent WORKFLOWS_ROOT і запис фактичних commit компонентів під час Docker build; прибрано приховування помилок інсталяції.
- Частково виконано i.0.0.0.80 (#80): додано повторну реєстрацію вузла після втрати відповіді за enrollment_id, інвалідацію облікових даних через rotate, durable self-test metadata і runtime_status ролей у API, UI та dispatch; додано міграцію PostgreSQL і перевірку outbound-only Compose.
- Посилено deployment-перевірки наявності migrate evidence, складу сервісів, стану модулів і відновлення runtime inventory після rollback.
- Частково виконано i.0.0.0.83 (#83): скасування ComfyUI більше не використовує глобальний /interrupt, пізні результати відкидаються; додано controlled HTTP перевірки шляху CORE → GPU Worker → ComfyUI → артефакт.
- У межах часткових робіт i.0.0.0.81 (#81) та i.0.0.0.83 (#83) додано media contract із SHA256, розміром і MIME та його перевірку на Worker і CORE; виправлено розпізнавання сигнатури MP4/MOV.
- Розширено regression та Browser E2E перевірки workflow, enrollment, runtime readiness, deployment, cancellation і цілісності медіа.
- У AGENTS.md встановлено спільну послідовність номерів для i, ir, lab і var.

## ПРАВИЛЬНА НАЗВА: 0.0.2.13
- Issue #77: екран моделей перероблено в розділ «Налаштування → Моделі» з показом локального каталогу Ollama, per-node розміщенням, готовністю вузлів, віком каталогу та керуванням pull/delete; додано попередження про застарілий каталог і pending-команду.
- Issue #78: додано `core/provider_switch.py` — збереження вибору backend у overrides із застосуванням при старті CORE, `GET /api/settings/providers` і `POST /api/settings/providers/{slot}` з контрактом persist → apply → verify → rollback; перемикання обмежено перевіркою switchable/configured.
- Issue #78: розширено `core/pull_executor.py` — durable operation для pull/delete, доставка команди на вузол через heartbeat, worker-authenticated прогрес і скасування, ping-контракт, `PlacementError`, відновлення orphaned-операцій після рестарту CORE та інвалідація model-кэшу на disabled/revoked вузлі.
- Issue #78: `POST /api/models/text/pull` тепер повертає запис operation, а не синхронний результат; додано `POST /api/models/voices/preview` з явними негативними шляхами (409 disabled/не налаштовано, 422 невалідний запит або невідомий голос, 502 недоступний runtime або порожнє аудіо).
- Issue #80: додано outbound-only renew/revoke вузла з перевіркою SAN, обмеженим строком дії та потрапленням старого serial у CRL; `core/api/workers.py` тепер віддає registry `runtime_status` для записів, що пішли offline, щоб dispatch не вважав застарілий запис готовим.
- Issue #80: `scripts/apply-deployment.py` додано rollback attestation та перевірку здорового стану попередніх сервісів; retry enrollment на transient 429/502/503/504 і транспортні помилки; `renew_node` тепер повертає `certificate_serial` і `certificate_expires_at`, щоб renew/revoke round-trip був підтверджуваним.
- Issue #81: розширено переходи станів Job — `SCRIPT_REVISION_REQUESTED` може повернутися у `SCRIPT_QUEUED`, а `VIDEO_PENDING_APPROVAL` може перейти у `SCRIPT_REVISION_REQUESTED`, щоб вільний текст правки застосовувався до генерації.
- Issue #81: перезбірка відео бере лише зареєстровані артефакти сцен через `_collect_reassembly_inputs` — упорядковано за індексом сцени, з дедуплікацією до найновішого артефакту та перевіркою SHA256; жодного globbing `images/`, `storyboard/`, `frames/`, бо там історичні версії, а лексикографічний порядок імен неправильний.
- Issue #81: усі відео-дії (`vid_ok`, `vid_reject`, `vid_edit`, `vid_regen`) прив'язані до чату, якому належить Job, а помилки перезбірки повідомляються власнику Job у Telegram.
- Issue #84: `secret_redact` тепер маскує URL userinfo (`https://user:pass@host`), query-string credentials (`?token=...`) та значення з `:` (Telegram-токени `123456:AAH...`); JSON із quoted keys, bearer, вкладені payload, traceback і Runner report redacted.
- Issue #84: audit-поверхні redacted — `core/operations.py` (operation audit) і `scripts/update-agent.py` (hash-chained update audit, ланцюг hash збережено); error-поверхні API redacted у `/api/integrations` та помилці Runner.
- Issue #84: `core/first_run.py::inspect_data_key` визначає effective-стан data key (був дефект: читав неіснуючий `.secret-store.key` і шукав поле `wrapped_data_key`, якого конверт не пише); додано `rotate_data_key` з атомарним backup і відкатом при збої; raw-ключ прозоро перезапечатується при появі passphrase.
- Issue #84: `/api/security/check` fail-closed — відсутній або непрочитний сертифікат і запечатаний ключ, який CORE не може відкрити, більше не потрапляють у `ok`; додано статуси `unreadable`/`unusable` і тексти remediation.
- Issue #84: `verify_node_certificate` відхиляє прострочений сертифікат навіть із дійсним serial, а непарсибельний або відсутній expiry вважається простроченим.
- Issue #84: секція «Безпека» в Angular показує effective store/certificates/integrations із локалізованими статусами та рядками SHA-256 і датами, замість лише прапорця OK.
- Issue #84: додано regression-перевірки no-secrets (audit, error, URL, Telegram, publisher), sealed-key lifecycle (rotation, restart, concurrency, crash, backup/restore на disposable storage) та disposable PKI (SAN, обмежений строк дії, expiry rejection, renew/revoke/CRL).

## ПРАВИЛЬНА НАЗВА: 0.0.2.12
- Issue #77: додано редактор Workflow Form+JSON, звіт валідації, перегляд і відновлення історії версій та структуровану відповідь 409 із залежностями під час видалення.
- Issue #78: додано фонове завантаження моделей Ollama з обліком operation, прогресом і запитом скасування в API та Angular UI; обмежено керування моделями роллю адміністратора й станом системи.
- Додано перевірку здорового стану попередніх сервісів під час відновлення deployment.
- Виправлено навігацію між списком job і виконанням, перевірку сесії під час переходів та повторюваний пункт налаштувань.
- Уточнено відображення готовності підключень, збереження секретів і підготовки оновлення; оновлено regression-перевірки та виправлено збірку екрана моделей.

## ПРАВИЛЬНА НАЗВА: 0.0.2.11
- Issue #74: Виправлено AuthGuard — редирект на головну сторінку (`/`) при виклику setup, якщо система вже налаштована (`configured: true`).
- Issue #75: Додано файл локалізації `uk.json` для ролей воркерів та оновлено відображення ролей у wizard створення вузлів.
- Issue #76: Створено `StoryboardComponent` із заповненими `data-testid="error-alert"` та кнопкою `data-testid="cancel-button"` для коректної обробки помилок розкадровки.

## ПРАВИЛЬНА НАЗВА: 0.0.2.10
- Browser E2E CI: pre-flight перевіряє `/api/status` з Basic-автентифікацією — без неї запит повертав 401 і крок падав на розборі порожньої відповіді.

## ПРАВИЛЬНА НАЗВА: 0.0.2.9
- Browser E2E CI: каталоги створюються за `$RUNNER_TEMP` у тому ж кроці, бо змінні з `GITHUB_ENV` доступні лише в наступних кроках workflow.

## ПРАВИЛЬНА НАЗВА: 0.0.2.8
- Browser E2E CI: CORE запускається з `nohup` і логом у файл, щоб процес не гинув разом із pipe кроку після першого запиту.
- Browser E2E CI: `CONFIG_ROOT`, `STORAGE_ROOT`, `JOB_ROOT` перенесено в `$RUNNER_TEMP` з готовими `installation.json` та `users.json` — runner не має прав на `/data`, тому запис профілю, пароля й system-state падав.
- Browser E2E CI: додано крок pre-flight, який перевіряє вхід обох E2E-облікових записів і видимість каталогу system-state для запущеного CORE до запуску тестів.
- Browser E2E: перевірка блокування кнопки в READ_ONLY стала детермінованою через перезавантаження сторінки; таймаут UI-входу тепер повертає причину відмови сервера замість абстрактної помилки.

## ПРАВИЛЬНА НАЗВА: 0.0.2.7
- Виправлено CI-перевірку публічної SPA-оболонки: `test_login_shell_is_public_while_api_stays_protected` вимагав `200` для `/login` навіть без скомпільованого `web-v2/dist`, де Angular-маршрут ще не існує; тепер обов'язковою є відсутність auth-захисту (`401`), а `200` перевіряється лише за наявності збірки UI.

## ПРАВИЛЬНА НАЗВА: 0.0.2.6
- Issue #75 S1: додано єдиний валідатор session identity `web-v2/src/app/core/session-identity.ts` (`resolveSessionIdentity`/`requireSessionIdentity`); валідна identity — лише `authenticated: true`, непорожній login і відома роль `admin|viewer`.
- Issue #75 S1: `SessionApiService.profile` більше не підвищує невідомі або відсутні ролі до `admin`; обидва clients, `AuthGuard`, `AdminGuard`, login і header використовують спільний валідатор.
- Issue #75 S1: `POST /api/session` не випускає admin-сесію для непідтверджених облікових даних — неправильні credentials повертають `401`; `core/security.py::_account_role` не підвищує невідомі ролі, вони деградують до `viewer`.
- Issue #75 S1/S6: публічна оболонка SPA (`/`, `/login`, `/v1/`) доступна без автентифікації, щоб guard-redirect мав куди вести; `/api/*` залишається захищеним (тест `test_login_shell_is_public_while_api_stays_protected`).
- Issue #75 S3: профіль отримав self-service поля `display_name` та `email` з серверним збереженням (`PUT /api/session/profile`, `core/security.py::save_account_profile`).
- Issue #75 S3: зміна власного пароля (`PUT /api/session/password`) з серверною password policy, перевіркою поточного пароля та відновлюваними помилками без розширення account scope.
- Виправлено UTF-8 Basic authentication: `AuthApiService` більше не використовує `btoa` (кирилиця кидала `InvalidCharacterError` і сторінка login зависала); додано спільний `basicCredentials()` на `TextEncoder`, який використовують обидва clients.
- Виправлено неASCII-безпечне порівняння credentials: `secrets.compare_digest` не приймає не-ASCII `str`, що давало `TypeError`; додано `core/security.py::_constant_time_equals` (порівняння UTF-8 байтів).
- Виправлено session token для неASCII-логінів: payload cookie тепер percent-encoded і не ламає розбір на `:` (`_session_token`/`_valid_session`), оскільки first-run wizard допускає Unicode-імена.
- Локальні запусти більше не пишуть поза проєктом: `CONFIG_ROOT`, `STORAGE_ROOT`, `UPDATE_STATE_DIR`, `JOB_ROOT` мають проєктний фолбек на Windows (`core/first_run.py`), а `pg_dump` пише у `var/tmp`; Linux-апаратні шляхи `/data/*` не змінені.
- CI: workflow `Browser E2E` готує несекретні E2E-облікові записи через `USERS_JSON` і передає `VERTEP_E2E_STATE_DIR`, щоб browser acceptance виконувався на реальному локальному backend.
- Тести: 3 немоковані browser E2E на реальному CORE (profile/password/logout, viewer без admin-достуку, system-state з прямими API-перевірками 401/403/423), контракти identity/profile/password, статичний контракт відсутності role-fallback і тест UTF-8 credentials.
- Перевірка: `python -m compileall -q core adapters worker scripts installer services tests`, `python -m pytest -q` (937 passed, 74 skipped), `web-v2` Playwright `session.spec.ts` + `rbac.spec.ts` (20 passed), `npm run build`, `git diff --check`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.5
- Issue #72: введено обов'язковий audio contract `audio_contract/v1`; валідація винесена в `_validate_tts_contract` і виконується до запису файлу, реєстрації артефакту, звільнення Worker та ack.
- Issue #72: contract звіряється з вимогами task (`provider`/`voice` обов'язкові, `model`/`language`/`speed` — лише коли task їх фіксує); Voice Worker передає `speed` у contract.
- Issue #73: додано `_publish_delivery_contract` — незмінний контракт доставки (version, path, sha256, size, mime) та durable `publish_intent` на Job; retry після втраченого ack публікує той самий артефакт.
- Issue #73: `_match_publish_receipt` корелює receipt з intent; невідповідна версія або sha256 відхиляються як FAILED, уже опублікований канал пропускається ідемпотентно.
- Issue #73: owner/lease перевірка publish-результату в `core/api/tasks.py` повертає 409 при розбіжності, не звільнюючи Worker і не підтверджуючи task.
- Issue #73: retry публікації переведено на обмежену експоненційну затримку (`PUBLISH_RETRY_BACKOFF_BASE`, `PUBLISH_RETRY_BACKOFF_CAP`); лічильник збільшується лише коли retry реально заплановано, intent очищається після PUBLISHED і NOT_CONFIGURED.
- Кросплатформна сумісність: `_save_offset_data` більше не падає на платформах без каталогових дескрипторів — додано `_fsync_directory`, durability гарантується на POSIX і не блокує збереження offset на Windows.
- Тести: 9 нових для publisher intent/receipt/backoff, `TestContractBeforeSideEffects` для voice, тест кросплатформної поведінки offset; POSIX-only тести отримали `skipif` і лишаються активними на CI.
- Виправлено номер рядка в allowlist `tests/test_core_generation_gate.py` для виклику `ScriptAgent` у `core/api/job_helpers.py`.
- Перевірка: `python -m compileall -q core adapters worker scripts installer tests`, `python -m pytest -q` (920 passed, 71 skipped), `git diff --check`.

## ПРАВИЛЬНА НАЗВА: 0.0.2.4
- Синхронізовано AGENTS.md із затвердженим Issue #107: новий функціонал ініціює виключно власник; лабораторія не створює продуктові ідеї або var.
- Уточнено автоматичне закриття підтверджених ir та безпечне перенесення невиконаного залишку в наступні ir без розширення scope.
- Зафіксовано 24/7, паралельність, безкоштовні AI-моделі, Angular Web + CLI, Telegram та мінімальне зберігання результатів.
- Документаційна зміна; тести не запускалися.

## ПРАВИЛЬНА НАЗВА: 0.0.2.3
- Доповнено AGENTS.md правилами пакетної перевірки ir, обмеженого делегованого закриття, запиту прав і погодженої консолідації залишку.
- Уточнено єдиний API лабораторії для CLI та окремої вебпанелі; технічне ТЗ — Issue #107.
- Документаційна зміна, без запуску тестів.

## ПРАВИЛЬНА НАЗВА: 0.0.2.2
- Оновлено AGENTS.md: обмеження обсягу лише нових Issues, збереження всіх наявних Issues без змін та незалежність від конкретного AI-інструмента.
- Додано governance автономної лабораторії: тип lab, погодження lab/var → i, незалежна перевірка ir, розмежування прав та заборона самостійної публікації.
- Документаційний коміт за прямим дорученням власника; тести не запускалися.

## ПРАВИЛЬНА НАЗВА: 0.0.2.1
- Issue #106: додано наскрізну кореляцію restart-операцій між CORE heartbeat, Worker і restart acknowledgement та перевірку ідентифікаторів запитів.
- Issue #106: update-agent отримав явний rollback, безпечну повторну спробу після помилки й захист від дублювання успішно прийнятих команд.
- Issue #106: посилено довговічний audit-журнал операцій і додано disposable subprocess/HTTP тести для restart, rollback та внутрішньої авторизації.
- Оновлено Update Center: відображення фази, прогресу й recovery state, локалізовані та адаптивні елементи керування, permission-denied сценарій.
- Виправлено локалізацію й пошкоджені шаблони розділів налаштувань, відновлено керування секретами та замінено native confirm у моделях спільним ConfirmService.
- Додано browser/static regression-перевірки для локалізації, адаптивності, update progress, recovery та заборонених UI-патернів.

## ПРАВИЛЬНА НАЗВА: 0.0.2.0
- Виправлено нестабільний audit-тест життєвого циклу storyboard task: repository journal тепер перевіряється за конкретним `task_id`, незалежно від паралельних фонових записів.
- Відновлено dependency injection для JobsApiService і WorkersApiService, через відсутність якого Angular-сторінки залишалися порожніми.
- Виправлено browser e2e harness для актуального Playwright API та усунуто помилки з неініціалізованими колекторами тестів.
- Вирівняно system info, керування ролями, recovery endpoint і відображення backend-помилок із контрактами Web UI та CORE API.

## ПРАВИЛЬНА НАЗВА: 0.0.1.99
- Issue #106: виправлено Telegram-доступ до callback за `chat_id`, захист від застарілих video callback та crash-safe збереження polling offset із `fsync` директорії.
- Issue #106: системні Telegram callback, кореляцію update request/result і фінальну доставку результатів зроблено стійкими до повторів та перезапуску CORE.
- Issue #106: CORE і Worker restart тепер підтверджуються зміною runtime instance та корельованим acknowledgement замість самого стану HEALTHY/READY.
- Issue #106: заборонено видачу нових задач вузлам у перехідних станах restart, update, rollback, disable, revoke і self-test.
- Issue #106: Full Self-Test отримав реальну write/fsync/delete перевірку сховища, інвентаризацію сертифікатів і правильний облік станів задач та недоступних провайдерів.
- Issue #106: відновлено Angular routes і шаблони Web UI, виправлено endpoint інтеграцій у proxy-середовищі та повернуто успішну production-збірку.
- Перевірено повний Python regression, update/security/fleet/recovery сценарії, Web UI contracts та Angular production build.

## ПРАВИЛЬНА НАЗВА: 0.0.1.98
- Оновлено Angular routes, компоненти та Settings; додано HTTP interceptors для помилок і loading state, сервіс стану завантаження та відповідні зміни UI-тестів.

## ПРАВИЛЬНА НАЗВА: 0.0.1.97
- Issue #79: Міграція web-v2 з VertepApiService на domain clients — 8 нових сервісів (AuthApiService, LogsApiService, SettingsApiService, SecurityApiService, SystemApiService, WorkersApiService, JobsApiService, ResourcesApiService + QueueApiService).
- Видалено `VertepApiService` (facade ~618 рядків), main bundle: 223 kB → 205 kB.
- Мігровано 28 компонентів: login, profile, header, setup, auth.guard, admin.guard, logs, secrets, integrations, telegram, models, security, update, dashboard, health, sidebar, system-info, roles, workflows, branding, published, jobs, job-detail, workers, worker-detail, characters, character-detail, brands, brand-channels.
- Додано Tab focus trap у ConfirmDialog.

## ПРАВИЛЬНА НАЗВА: 0.0.1.96
- i.0.0.0.87 Task 2: Fault-injection coverage — disk-full/fsync, drain timeout, signed immutable downgrade rejection, missing root metadata, rollback invocation, rollback-on-failure tests.
- i.0.0.0.97 Task 2: POSIX durability — _save_offset_data atomic write (temp+fsync+rename) tests; offset-before-processing idempotency test; restart-from-saved-offset test.

## ПРАВИЛЬНА НАЗВА: 0.0.1.95
- i.0.0.0.97 Task 1: vid_ok actor verification — video approval/rejection перевіряє chat_id проти job.source; чужий chat отримує "Доступ заборонено".
- i.0.0.0.97 Task 2: Polling durability — `_interruptible_sleep` для 429/retry delays переривається `stop()`; negative offset, corrupted file fallback, idempotent callback test coverage.
- Тести: 7 нових тестів (polling negative offset, corrupted file, interruptible 429, interruptible retry, idempotent callback, vid_ok wrong chat, vid_ok correct chat).

## ПРАВИЛЬНА НАЗВА: 0.0.1.94
- Issue #94: Виправлено system_test endpoint — переход на Job.scenes замість job.get('plan') для Pydantic Job (0.0.1.94)
- Issue #94: Вирівнювання результату full self-test з фактичними провайдер/сертифікат/storage/task-failures (empty inventory та failed tasks → UNHEALTHY)
- Issue #94: Додано приймачі тести для system_test endpoint (task_results з Pydantic сценами, UNHEALTHY при порожньому provider matrix, нульових сертифікатах, невеликих та провалених задачах)
- Тести: 5 нових тестів у `tests/test_api.py` (system_test full scenarios)
- core/app.py: Додано `Job` до імпортів; available_worker у system_status тепер передає коректних аргументів (workers list + dummy Job)

## ПРАВИЛЬНА НАЗВА: 0.0.1.93
- i.0.0.0.87 Task 1: Worker RESTARTING тепер викликає `request_local_update(action='restart')` замість лише status/log — restart consumer тригериться через update-agent, аналогічно UPDATE/ROLLBACK.
- i.0.0.0.87 Task 2: Fault-injection тести — concurrent lease fencing, stale lock acquisition, audit hash chain tamper/truncation, corrupt/empty/missing-fields status.json recovery.
- Тести: 10 нових тестів у `test_update_security.py` (restart consumer trigger, concurrent lease, audit tamper, truncated entries, empty/missing-fields status recovery).

## ПРАВИЛЬНА НАЗВА: 0.0.1.92
- i.0.0.0.72 Task 1: Audio contract/checksum обов'язковий — `_persist_tts_contract` відхиляє відсутній contract та sha256; pre-validation у `tasks.py` reject TTS results без contract/provider/voice; duplicate result обробляється ідемпотентно.
- i.0.0.0.72 Task 2: Controlled TTS lifecycle — `TTS_GENERATING`/`TTS_READY` додані до restart recovery set; `_pending_voice_scenes` включає PENDING сцени для коректного re-dispatch; tests: cancel, pause, duplicate, worker loss, restart recovery, metadata flow.
- Тести: 15 acceptance-тестів (`test_voice_acceptance.py`), оновлено generation gate allowlist та `test_features.py` для контракту.

## ПРАВИЛЬНА НАЗВА: 0.0.1.91
- Розширено Telegram system callbacks, звітування стану та self-test; додано перевірки системних операцій і захист повторного підтвердження відео.

## ПРАВИЛЬНА НАЗВА: 0.0.1.90
- i.0.0.0.70: CORE isolation — вилучено LOCAL_WORKER_FALLBACK paths для Text/Storyboard/Publisher.
- Замінено дефолти LOCAL_WORKER_FALLBACK: `"true"` → `"false"` в job_helpers.py (3 місця), jobs.py (publish endpoint), storyboard.py.
- `_publish_to_channel()` у app.py тепер диспатчить публікацію через task queue замість прямого виклику `providers.publisher().publish()`.
- Додано regression tests для static gate alias/indirect calls.

## ПРАВИЛЬНА НАЗВА: 0.0.1.89
- i.0.0.0.67: Додано regression tests для всіх 6 sub-issues issue #67.
- Tests: `test_character_create_does_not_default_did_samogon` — перевіряє автогенерацію System ID.
- Tests: `test_backup_unconfigured_returns_503` — перевіряє помилку при відсутності BACKUP_URL.
- Tests: `test_workflow_edit_without_force_rejected` — перевіряє захист built-in workflows від перезапису без force.

## ПРАВИЛЬНА НАЗВА: 0.0.1.88
- i.0.0.0.67: Виправлено створення Jobs, форму персонажа, редагування сценаріїв та Backup UI.
- Telegram Job Creation (#67): покращено діагностику помилок — повідомлення тепер містить конкретну причину замість generic тексту.
- Manual Job Creation (#67): workflow select тепер використовує повний шлях `workflows/<type>/<name>.json` замість окремого `name`, що усуває помилку "Invalid workflow: Workflow must use workflows/<task_type>/<name>.json".
- Scenario Edit (#67): виправлено неспівпадіння `kind`/`type` між фронтендом та бекендом; додано `force=true` для перезапису built-in сценаріїв.
- Character Create (#67): автогенерація System ID замість placeholder "did_samogon".
- Backup Error Handling (#67): `_internal_api()` повертає зрозумілі помилки (503/502/504) замість generic HTTP 502 при недоступності backup-сервісу.
- Tests: 3 regression тести для workflow path validation та незалежності Telegram/manual-create code paths.

## ПРАВИЛЬНА НАЗВА: 0.0.1.87
- Real Test Runner (#66): заміна `gh` CLI на GitHub REST API (`urllib.request`), повний 40-символьний SHA deployment identity, 9 нових health check probes для S03-S08 (postgres_tcp, redis_tcp, ollama_probe, comfyui_probe, gpu, tts, publisher, backup, monitoring), розширений secret redaction (JSON key-value, credentials, access_key, client_secret, jwt_secret, encryption_key, internal_api_key), retry_report зберігає version/commit_sha.
- Real Tests GitHub Reporter (#66): `_already_reported` пробрасує transient errors замість поглинання, module-level функції `_post_comment`/`_get_comments`/`_close_issue`/`_api_request` через `urllib.request`.
- Storyboard Approval (#66): version-bound approval — `approve()` приймає `expected_image_version` для захисту від stale approvals (як video approval).
- Concurrent Revision Guards (#66): блокування `sb_edit`, `sb_img_edit`, `sc_edit`, `vid_edit` при наявності pending revision.
- Telegram Admin Chat (#66): всі destructive callbacks (approve, reject, publish_*, sb_*, sc_*, vid_*, cancel) перевіряють `is_admin_chat(chat_id)`.
- Publication Guard (#66): `_publish_to_channel` перевіряє `approval_status == "approved"` перед публікацією.
- Video Regeneration (#66): `_finalize_video_regenerate` використовує `_collect_active_storyboard_images()` замість glob по всіх versions.
- Polling Offset (#66): `_save_offset_data` зберігає offset на диск ДО оновлення in-memory offset.
- Bootstrap (#66): Docker/Compose version verification після встановлення, `jq` додано до Dockerfile.
- Web UI (#66): вибір історичних storyboard versions через dropdown, `active_image_version` в Job model, approve storyboard передає `image_version`.
- Storyboard Task Lifecycle (#64): claim переходи QUEUED → GENERATING, rejected results НЕ звільняють worker, `regenerate_script` зберігає revision request.
- Operations (#64): видалено unreachable `return operation` після early return.
- Tests: 825 passed (0 failed), 5 generation gate passed, 8 тестів `TestSecretRedaction`, 5 тестів `TestBootstrapDockerCompose`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.86
- Виправлено перемикання розділів налаштувань через меню та історію браузера: активна вкладка використовує Angular signal.
- Оновлено Browser E2E відповідно до навігації через query parameters; виправлено перехоплення та очікування запиту правок сценарію.
- Ліміти запитів Browser E2E передаються безпосередньо процесу CORE у CI, щоб повний прогін не блокувався HTTP 429.

## ПРАВИЛЬНА НАЗВА: 0.0.1.85
- Backup Service: `health()` більше не створює директорію автоматично — очікує примонтовану `BACKUP_ROOT` (production bind mount `./backups:/data/backups` у `deploy/docker-compose.yml`)
- Backup Service: оновлено документацію `docs/backup-restore.md` про production storage contract
- Tests: додано `tests/test_backup_read_only.py` — перевірка production storage contract (BACKUP_ROOT, read_only, tmpfs, secrets)

## ПРАВИЛЬНА НАЗВА: 0.0.1.84
- Image Storyboard Gate (Issue #60): розширено `_image_storyboard_gate` — блокування asset generation без approved storyboard, авто-queue з LOCAL_WORKER_FALLBACK
- Audit для Backup (Issue #60): додано `audit_entry` при запуску backup через Telegram
- Idempotency Keys: `create_operation` приймає `idempotency_key` для дедуплікації операцій
- Legacy Migration (Issue #60): `ensure_persistent_user_data_legacy_migration` — міграція ефемерних даних з `/app/{characters,brands,workflows}` та `./{characters,brands,workflows}` в persistent storage
- Backup Service: додано `_restore_confirmations` + `_confirm_lock` для tracking restore confirmations
- Tests: `_complete_storyboard_task` helper, backup/restore tests, role services imports, telegram restore test fixes
- Web UI Settings: sidebar queryParams `{ tab: 'system' }`, settings component OnDestroy/OnInit + Router для tab handling

## ПРАВИЛЬНА НАЗВА: 0.0.1.83
- Real Tests Runner (#62): A1-A4 — виправлено `NameError` (`status.value` → `result.status.value`), scenario-specific success policy, автоматичне додавання mandatory checks, `_redact_secrets()` для report/comment
- Real Tests GitHub Reporter (#62): A5-A8 — `_git_commit()` пріоритетний SHA (GITHUB_SHA → VERSION → git), `can_close_issue` strict (all mandatory PASS, version/SHA match, one-time use), `_gh()` returncode check, `_gh_env()` strict secrets, `_already_reported` fix repo param
- Real Tests Idempotency (#62): A9 — `list_pending_reports()`, `recover_pending_reports()` для restart recovery
- Real Tests API (#62): A11 — destructive confirmation gate (`confirm_destructive=true`) для POST /api/real-tests/run
- Web UI Storyboard (#62): B1 — image_status маппінг через `statusLabel`, `canRegenerateImage()`/`canRevisionImage()` guards для mutation policy
- Setup Wizard (#62): C1 — backend options з сервера замість хардкоду, `backend_selected` binding fix; C2 — retry logic (3 attempts) для `loadHealth` та `complete`, `healthError` signal з retry кнопкою

## ПРАВИЛЬНА НАЗВА: 0.0.1.82
- GitHub Reporter (#53): явний `gh --repo` для всіх команд, перевірка version/SHA перед закриттям Issue, secret-based token config замість `_is_configured()`
- Real Tests Runner: `_git_commit()` використовує SHA релізної версії, покращений fallback до git
- Paths consistency (#53): `health_checks.py`, `backup_service.py`, `worker/service.py` — єдиний `_PROJECT_ROOT` для шляхів backup/redis замість хардкоду `/data/backups`, `/var/lib/redis`
- Setup Wizard: додано `backend_options`/`backend_selected` до форми, валідація обраного бекенду перед `complete()`
- Tests: `test_role_services.py` використовує `tmp_path` для Redis dump path

## ПРАВИЛЬНА НАЗВА: 0.0.1.81
- Monitoring/Alerts (#53, #19): alert lifecycle E2E (failure→acknowledge→recovery→resolved), restart persistence, /api/alerts always JSON, Prometheus /metrics text format; 27 tests passed.
- Logging (#53, #18): secret redaction persists to log files; `secret_redact()` scrubs worker text before file write and read.

## ПРАВИЛЬНА НАЗВА: 0.0.1.80
- Domain clients migration (#25): вилучено `Record<string, unknown>` з `api.service.ts` для `saveWorkflow`, `deleteWorkflow`, `getHealthHistory`, `getSecurityCheck`; додано типізовані DTO `WorkflowSaveResponse`, `WorkflowDeleteResponse`, `HealthHistoryResponse`, `SecurityCheckResponse`; оновлено `ResourcesApiService` та `SetupApiService` на новий контракт.

## ПРАВИЛЬНА НАЗВА: 0.0.1.79
- Rolling update (#53, #15): додано `_cleanup_cancelled_workers` — очищення residual update-команд (`desired_state`, `update_target_version` тощо) на worker-ах після cancel rollout; self-test binding перевіряє `checked_at > phase_started_at` для запобігання stale PASSED результатам.
- Monitoring (#19): розширено Prometheus scrape inventory — `vertep-core`, `vertep-workers` (DNS SRV discovery), `node-exporter`, `loki`, `prometheus` self-scrape; додано алерти `VertepJobFailureSpike`, `VertepDeadLetterTasks`, `VertepQueueBacklog`, `VertepWorkerOffline`, `VertepWorkerPartialOutage`, `VertepNodeExporterDown`; тести `test_monitoring.py` (Prometheus scrape inventory + alert rules).
- Update security (#15): `_has_interrupt_evidence` виявляє durable evidence (audit.jsonl, pending requests) коли `status.json` нечитабельний, запускає recovery замість silent failure; 6 нових тестів `test_update_security.py`.
- Worker self-test (#53, #12): `available_worker` виключає worker-ів з DISABLED/RESTARTING/REVOKED `desired_state` з претендентів на claim tasks.
- ComfyUI Docker: додано ComfyUI-VideoHelperSuite (VHS) плагін до NVIDIA Docker image.
- Domain clients migration (#25): типізовані DTO для workers/health, node/status, health/history, security/check, workflows, health metrics, security certificates у web-v2.
- AGENTS.md: оновлено правила роботи з Issues (розділ 29) — пряме локальне виправлення без обов'язкового Issue, створення Issue лише за явною командою.

## ПРАВИЛЬНА НАЗВА: 0.0.1.78
- Rolling update (#53, #15): виправлено one-node-at-a-time rollout та canary promotion; `reconcile_rollout` коректно переходить DRAINING → UPDATING → SELF_TESTING → READY; self-test binding перевіряє `checked_at > phase_started_at`; тести `test_rolling_update.py` проходять (10/10).

## ПРАВИЛЬНА НАЗВА: 0.0.1.77
- Domain clients migration (#25): додано типізовані DTO для `workers/health`, `node/status`, `health/history`, `security/check` — `WorkersHealthResponse`, `WorkerHealthItem`, `NodeSystemStatusResponse`, `HealthHistoryResponse`, `SecurityCheckResponse`; оновлено `WorkersApiService` та `SystemApiService` на новий контракт; видалено `Record<string, unknown>` для цих ендпоінтів.

## ПРАВИЛЬНА НАЗВА: 0.0.1.76
- Job UI (#23): структурований timeline (`event_log` з `JobEvent`) показується незалежно від legacy `events` масиву; `structuredEvents()` передає `attempt`, `worker`, `task`, `artifact`, `error` контекст; legacy fallback вилучено.
- Fleet/Queue (#25, #26, #28): worker restart/update пов'язані з реальним consumer у `worker/service.py` (обработка `RESTARTING` desired_state, перевірка статусу перед claim); dispatcher gating по `tested_capabilities` без fallback до `declared`; `DISABLED/RESTARTING/REVOKED` блокують нові claims.
- Domain clients migration (#25): мigiровано fleet, workers, queue, publishing, system endpoints на типізовані DTO (`MetricsResponse`, `IntegrationStatusResponse`, `BackupListResponseDTO`, `NodeActionResponse`, `NodeRevokeResponse` тощо); видалено `Record<string, unknown>` для цих доменів.
- Key lifecycle (#27): OpenSSL signing flow виправлено (TypeError у `generate-root-metadata.py`); всі 4 тести `test_key_lifecycle.py` проходять; rotation/recovery/tamper/expiry/revocation/channel/downgrade acceptance пройдено.
- Release qualification (#27): `qualify-release.py` перевіряє cross-artifact consistency (version/SHA/digests/signatures між images, manifest, SBOM, checksums, bundle).
- Infrastructure qualification (#33): `qualify_infrastructure.py` S01–S08 scenarios catalog, pytest integration, JSON proof structure.
- CORE Generation Gate (#31): `finalize_job` використовує `providers.video_engine().render()` замість прямих `AssemblyProvider` викликів; VideoEngine обертає native FFmpeg або диспатчить remote engines.
- Всі автоматизовані тести: 792 passed, 54 skipped; web-v2 build успіх.

## ПРАВИЛЬНА НАЗВА: 0.0.1.75
- Виправлено CORE Generation Gate (Issue #31): `finalize_job` тепер використовує `providers.video_engine().render()` замість прямих викликів `AssemblyProvider`. VideoEngine обертає native FFmpeg assembly або диспатчить у зовнішні двигуни (MoneyPrinter/ShortGPT) за конфігурацією. Усуває прямі execution-виклики з CORE відповідно до архітектури control-plane.
- Пройдені всі автоматизовані acceptance тести: video revision/versioning, regeneration path, restart recovery, fleet controls, queue semantics, key lifecycle, release qualification, update security, infrastructure qualification, core generation gate, API client contracts (788 passed, 54 skipped).

## ПРАВИЛЬНА НАЗВА: 0.0.1.74
- Monitoring (#19): додано persistent `core/alert_store.py` — entity alert з stable id/source/job/node, lifecycle firing/acknowledged/resolved, acknowledge (actor/time), retention і dedup; `/api/alerts` переписано на цей store (recovery розвʼязує й зберігає історію, не стирає).
- Monitoring (#19): додано readiness gate `/api/health/ready`, що повертає HTTP 503 при UNHEALTHY, щоб успішний `curl` health-проби не означав healthy; виправлено `/api/watchdog/report` — async handler з `await request.json()`, коректна серіалізація та persistence/history + HTTP contract tests.
- Monitoring (#19): `read_logs` читає ротовані `*.jsonl.1..N`, фільтрує до tail (`level`/`job_id`/`node_name`/`before`) та підтримує сторінковий курсор `before`.
- Monitoring/Health (#19): `check_postgres`/`check_redis`/`check_gpu`/`check_core_api` розрізняють `not-applicable` (None) і `required-but-unavailable` (False), щоб не мітити необовʼязкові компоненти як healthy/unhealthy.
- Security (#18): додано `secret_redact()` — редокція secret-подібних значень (access_token/api_key/client_secret/refresh_token/bearer тощо) у `JsonFormatter` та `ingest_logs`; тести на synthetic secret.
- Security (#18): розширено `/api/security/check` — крім довжини env values, показує стан sealed encrypted secret-store, статус TLS/сертифікатів і readiness integrations.
- RBAC/admin fix: основний адміністратор інсталяції зберігає роль `admin` за застарілої `viewer` у записі/сесії (`core/security.py`); `web-v2` session/profile/guard узгоджено — некоректна роль веде на login, admin бачить Settings навіть при помилці повторного запиту профілю.
- Тестова інфраструктура: `conftest.py` — hermetic `CONFIG_ROOT`/`STORAGE_ROOT` + `installation.json` для обходу First-Run 503 guard в усій suite; reset alert store між тестами; додано `tests/test_monitoring_api.py` та `tests/test_primary_admin_role.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.73
- Додано immutable-версіювання відео: `VideoVersion` (sha256, approved, revision_note), версіоновані файли `final/video-v<N>.mp4`, backward-compat вказівник на `final/video.mp4`, збереження затвердження на версії та відновлення після рестарту за схваленим/очікуваним станом.
- Додано структурований `VideoRevision`, прив'язаний до версії; `VIDEO_REVISION_REQUESTED` тепер допускає перехід у `VIDEO_GENERATION` або `ASSEMBLY`.
- Telegram-колбекі затвердження відео прив'язані до версії (`job_id:version`), відхилення stale-approval, захист від подвійної регенерації (`video_regenerating`).
- Додано `revision` для сценарію: ревізія передається в script-задачу та LLM-промпт; дефолт `LOCAL_WORKER_FALLBACK` змінено на `false`; нова обробка стану `SCRIPT_QUEUED`.
- Додано `runtime_status` воркера (ONLINE/PENDING_SELF_TEST) та збереження `self_test_capabilities` при поданні self-test; dispatcher враховує лише підтверджені `tested_capabilities` без fallback до declared і не видає задачі вузлам із непройденим runtime self-test.
- Publisher: розділено перманентні та транзиентні помилки (`NOT_CONFIGURED` повертає receipt без retry; network/timeout/rate-limit — retry), додано `publish_retry_count` та `published_channels`.
- Додано Real Test Runner: пакет `core/real_tests/` (runner, scenarios, github, storage, models), API `/api/real-tests/*`, операцію `real_test` у стані `MAINTENANCE`, мапінг `rt_issue` у `SCENARIOS` та idempotентне звітування в GitHub Issues.
- Додано release gate: `scripts/check-release-gate.py` та новий крок `release-gate` у `.github/workflows/release.yml`, що перевіряє успішність CI та Browser E2E для точного SHA (пермісія `actions: read`).
- Web UI `web-v2`: session-запити через Basic Authorization, `AuthGuard` пропускає лише авторизовану сесію, єдине джерело ролі через `PolicyService`, рефакторинг sidebar за групами, a11y confirm-dialog (фокус/Escape/відновлення фокуса), поля `runtime_status` у моделі worker.
- Реорганізовано `.gitignore`; додано agent skill `.github/agents/code-error-checker.agent.md`; додано тести `test_real_tests.py`, `test_video_regeneration_path.py`, `test_video_restart_recovery.py`, `test_video_revision_versioning.py`, `test_web_ui_contracts.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.72
- Перенаправлено тести bootstrap wizard на Angular Web UI `web-v2/src/app/setup/setup.component.html`.
- Виправлено `core/api/setup.py::first_run_health`: Redis став OPTIONAL, DRIVER_REQUIRED не блокує ready, помилки PostgreSQL з деталями.
- Виправлено `core/real_tests/models.py`: `utc_now` → `datetime.now(timezone.utc).isoformat()`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.71
- Оновлено VERSION до 0.0.1.71, додано новий блок у CHANGELOG.md, створено releases/0.0.1.71.md, виправлені помилки в bootstrap.sh та тестах, підготовлено до релізу.

## ПРАВИЛЬНА НАЗВА: 0.0.1.70
- Усунуто протиріччя в `AGENTS.md` (C1–C7): динамічне формулювання нумерації; таксономія Issues `i`/`ir` (`ri`/`rt` — історичні аліаси); Browser E2E gate для точного SHA у release workflow; GitHub-канон джерела оновлень і встановлення; межа control-plane/execution у CORE; `web-v2` як активна адмінпанель.
- Перейменовано 7 Issues `ri`/`rt` → `ir` (#34, #35, #40, #47, #50, #54, #57).
- Плоский каталог `docs/` (26 файлів, без підкаталогів): 18 нових повних викладів українською, перейменування в lowercase, підняття файлів з `architecture/`/`refactoring/` (каталоги видалено), шапки `Статус/Аудиторія/Канон`; `_issue36.md` видалено.
- `README.md` повністю українською; реліз-секція вирівняна під `AGENTS.md` §3.
- Відновлено 63 відсутні `releases/*.md` (58 з пунктів `CHANGELOG.md`, 5 реконструкцією з `git show`); виправлено заголовки `0.0.0.90`, `0.0.0.91`, `0.0.0.92` на `# Vertep <версія>`.
- Оновлено шлях gate-документації в `tests/test_core_generation_gate.py` і посилання в `AGENTS.md` §4.1 після переїзду `docs/architecture/` у плоский `docs/`.
- Включено присутні в робочому дереві локальні тести Telegram System Operations (`tests/test_telegram_system_operations.py`, +290 рядків: access denial, idempotency, failure paths, restart worker/node flows, cancel); повний suite зелений.

## ПРАВИЛЬНА НАЗВА: 0.0.1.69
- Виправлено shallow copy leak у хелпері `resign()` тесту `test_key_lifecycle.py`: `dict(metadata)` замінено на `copy.deepcopy(metadata)`, що запобігає мутації оригінального `metadata` при зміні `release_keys` через повернений словник.
- Виправлено flaky тест `test_job_list_status_exact_filter`: видалено ненадійний `cancel` (race condition з асинхронним pipeline), тест тепер фільтрує за статусом, який сервер фактично призначив job.

## ПРАВИЛЬНА НАЗВА: 0.0.1.68
- Виправлено shallow copy leak у хелпері `resign()` тесту `test_key_lifecycle.py`: `dict(metadata)` замінено на `copy.deepcopy(metadata)`, що запобігає мутації оригінального `metadata` при зміні `release_keys` через повернений словник. Це усуває регресію, де `validate(metadata, ...)` падав з `RuntimeError: Root metadata signature threshold was not met` (canonical змінився, підписи залишились старими).

## ПРАВИЛЬНА НАЗВА: 0.0.1.67
- Фікс тесту `test_root_metadata_fail_closed_security_cases`: tampered metadata (revoked, wrong_channel) тепер перепідписується через новий `resign()` хелпер перед валідацією; підпис перевіряється раніше нормалізації полів, тому будь-яка зміна поля вимагає фрешного валідного підпису. 3/4 тестів key_lifecycle тепер прходять на Linux CI; останній окремий flaky тест `test_job_workspace_contracts.py::test_job_list_status_exact_filter` не пов'язаний зі змінами.

## ПРАВИЛЬНА НАЗВА: 0.0.1.66
- Доопрацьовано signing-flow root metadata у `scripts/generate-root-metadata.py`: `build_metadata` тепер підписує метадані **приватним** ключем, а в `release_keys[].sha256` записує дайджест **публічного** ключа (`_public_sha256` через `openssl pkey -pubout`). Це робить метадані, продуковані інструментом підпису, сумісними з `core/update_trust.validate_root_metadata`/`authorize_release_key`, які перевіряють саме публічні ключі (`docs/RELEASE_KEY_CEREMONY.md`). Раніше інструмент підписував публічним файлом і пінив дайджест приватних байтів.
- Переписано `tests/test_key_lifecycle.py` на узгоджений ланцюг: приватний signing store (через `generate-root-metadata.generate_key`) + публічний verification keyring (для `core/update_trust`). Ці 4 тести раніше скипались на Windows (немає openssl) і падали на Linux CI; тепер вони відображають робочу модель підпису/ротації/ревоукції/authorize.
- Разом із фіксом 0.0.1.65 (невалідний `Popen(..., check=True)`) це закриває реліз-блокуючий дефект інструмента генерації root metadata.

## ПРАВИЛЬНА НАЗВА: 0.0.1.65
- Виправлено реліз-блокуючий баг у `scripts/generate-root-metadata.py::sign_metadata`: `subprocess.Popen(..., check=True)` — невалідний аргумент (Popen не приймає `check`), що спричиняв `TypeError` і падіння 4 тестів `tests/test_key_lifecycle.py` на Linux CI. Замінено на `subprocess.run(check=True, input=..., capture_output=True)` з тим самим конвеєром (openssl dgst → base64-сигнатура). Тести скипаються на Windows, тому локальний `pytest` попередньої версії не виявляв дефект.

## ПРАВИЛЬНА НАЗВА: 0.0.1.64
- Issue #36 (i.0.0.0.33, #6): Web UI розкадровки тепер показує самі scene preview зображення inline через `<img>` (`data-testid="scene-preview-image"`), а не лише artifact ID і посилання; додано хелпер `previewImageUrl()` у `web-v2/src/app/jobs/job-detail.component.ts`.
- Issue #36: розширено `tests/test_browser_e2e.py::test_storyboard_review_with_artifacts_and_approve` перевіркою рендерингу inline-зображень усіх сцен та правильного `src` (artifact download endpoint).
- Виправлено регресію `tests/test_release_qualification.py::test_role_isolation_failure_is_reported`: харнесс став JSON-обізнаним (parse/mutate `config/node_roles.json`), оскільки каталог ролей було переформатовано в багаторядковий JSON у 0.0.1.60, і старий рядковий `.replace()` більше не збігався.

## ПРАВИЛЬНА НАЗВА: 0.0.1.63
- Розширено `core/app.py` (+541/-39): додано endpoints для керування системними операціями (restart, update, health, recovery); покращено обробку станів системи та операцій.
- Оновлено `core/system_state.py`: уніфіковано логіку визначення стану системи.
- Додано `tests/test_telegram_system_operations.py` (+232 рядки): покриття для access denial, idempotency, failure paths, restart worker/node flows, cancel.
- Додано `tests/test_api_client_contracts.py`: перевірка контрактів API clients.

## ПРАВИЛЬНА НАЗВА: 0.0.1.62
- Перероблено `scripts/qualify-release.py` (117 змін): покращено логіку кваліфікації релізу, додано нові перевірки та покриття помилок.
- Додано допоміжні тимчасові скрипти `_old_test_rqual.py` та `_repro_isolation.py` для діагностики.

## ПРАВИЛЬНА НАЗВА: 0.0.1.61
- Розширено `core/operations.py` (+304 рядки): новий модуль операцій системи з endpoint'ами для керування restart/update/health/recovery.
- Оновлено `core/app.py` (+317/-): інтеграція нових операційних endpoint'ів, покращена обробка станів.
- Розширено `core/api/job_helpers.py` (+36): покращена логіка підготовки та диспетчеризації job.
- Оновлено `core/api/storyboards.py` та `core/storyboard.py`: покращена робота зі storyboards.
- Оновлено `core/image_storyboard.py`, `core/storyboard_telegram.py`, `services/backup_service.py`, `adapters/telegram.py`.
- Додано тести: `tests/test_storyboard.py` (+59), `tests/test_role_services.py` (+77), `tests/test_admin_recovery_and_configs.py` (+14).

## ПРАВИЛЬНА НАЗВА: 0.0.1.60
- #25: додано окремі Web UI API clients для Queue, Publishing, Operations, Setup, Storyboard і Session; типізовані SessionResponse, OperationAck, LogQuery, StoryboardActionRequest, PublishRequest та BackupListResponse.
- #25: додано RemoteState/RemoteMutation для станів запитів і мутацій; Alerts та секцію Backup переведено на OperationsApiService, зі станами завантаження, помилок, повтору та блокуванням повторної мутації під час виконання.
- #26: у Fleet detail уніфіковано update_state; уточнено вихід із quarantine, додано revoke через node actions та відкликання runtime-only Worker через endpoint revoke. Це зміни контракту й станів, а не завершена реалізація restart/update на host.
- #28: Queue API отримав scheduled/ready/inflight/dead_letter, totals, пагінацію dead-letter, generation/refresh та job_status; повторне додавання queued/inflight task через retry повертає 409.
- #28: додано облік мутацій черги, перевірку membership, RLock для вкладених операцій та детермінований порядок повернення прострочених leases. Dispatcher враховує composite load score, required_tags/scheduler_tags та scheduler_dispatch_count при виборі Worker.
- #28: додано recovery-гілки для втраченого Voice/Storyboard Worker із поверненням завдань у dispatch; required_tags передаються із JobCreate до JobStore.
- #27: розширено root metadata CLI параметрами version, existing-metadata та revoked; validator перевіряє однакову версію з іншим digest, threshold і boolean revocation. Оновлено документацію rotation/recovery; повний signing flow залишається незавершеним.
- #27: каталог ролей отримав version/catalog_sha256; runtime manifest, validator, registry та deployment враховують службові metadata поля окремо від ролей. Qualification розширено перевірками required images, platform/digest, manifest і SBOM та налаштовано на каталог фактично зібраного runtime bundle.
- #31: додано статичний CORE generation gate, документ класифікації викликів і посилання в AGENTS.md. Gate містить тимчасові винятки; повне усунення direct execution у CORE цим релізом не заявляється.
- #33: додано qualify_infrastructure.py із каталогом S01–S08, вибором сценаріїв, запуском наявних pytest targets і JSON proof version/commit/environment/result/error; автоматизована infrastructure acceptance залишається частковою.
- Додано файли contract tests для API clients, Fleet controls, Queue semantics, key lifecycle, CORE generation gate та infrastructure harness; уточнено ізоляцію file-backed Worker/channel стану між тестами та перевірку metadata каталогу в deployment tests. Наявність тестів не означає їх успішного виконання.
- #55: в AGENTS.md заборонено самовільно вигадувати функціональність або розширювати acceptance під час реалізації, аудиту, перенесення чи закриття Issues.
- #58: додано явний workflow_dispatch параметр skip_tests (за замовчуванням false); цей реліз підготовлено без запуску тестів за прямим дорученням користувача, автоматичний CI для його commit пропущено. Збірка, підписування й перевірка релізних артефактів залишаються обов'язковими.
- Межі виконання: #23 уже задокументовано у 0.0.1.59; закриття #23/#25/#26/#27/#28/#31/#33 означало перенесення залишку, а не завершення всього scope. Невиконані вимоги залишаються в #56, реальні випробування — у #57 та пов'язаному #35. Відомий збій Popen(..., check=True) у generate-root-metadata.py не виправлений цим релізом; результати попереднього аудиту не є новим тестовим прогоном.

## ПРАВИЛЬНА НАЗВА: 0.0.1.59
- Додано структуроване сховище подій job: модель `JobEvent` та поле `Job.event_log`; `JobStore.event()`/`update()` фіксують події з реальним timestamp і структурованими полями (state, attempt, node, task_id, artifact_id, error); події створення та відновлення після рестарту також записуються в `event_log`.
- Розширено `GET /api/jobs` серверними фільтрами та пагінацією: `status`, `status_group`, `search`, `page`/`per_page`; додано групи статусів `STATUS_GROUPS`; legacy plain-array контракт без параметрів збережено.
- Додано endpoint `GET /api/jobs/{job_id}/events` — структурована часова лінія job із реальних подій backend без парсингу рядків.
- Web UI V2: список job переведено на серверну пагінацію/фільтрацію (`listPage`, сигнали `pagedJobs`/`total`/`pages`, `onSearchChange`/`onGroupChange`); додано API `events()`/`listJobsPage()` та типи `JobEvent`/`JobListQuery`/`JobPage`.
- Job-detail: банер конфлікту версії показує актуальну та локальну версію та кнопку «Застосувати зміни знову» (`reapplyAfterConflict()`); таймлайн рендериться зі структурованої `event_log` (type/state/node/task_id/artifact_id/error).
- Тести: нові backend contract тести `tests/test_job_workspace_contracts.py`; Playwright-тести `jobs-actions`/`jobs-crud` оновлено під paginated відповіді API.

## ПРАВИЛЬНА НАЗВА: 0.0.1.58
- Уточнено AGENTS.md: аудит Issues не дозволяє push/release; створення гілок потребує прямого доручення користувача; staged зміни не можна скидати.
- Відновлено документальну послідовність 0.0.1.55 → 0.0.1.56 → 0.0.1.57; додано відсутні release notes, синхронізовано поточну версію без переписування Git history.
- Прибрано повторений заголовок 0.0.1.53 та уточнено обмеження video revision у нотатках 0.0.1.55; невиконаний acceptance обліковується в Issue #49.

## ПРАВИЛЬНА НАЗВА: 0.0.1.57
- Commit 1c1ed3f45d2425aa08cea04d4bdfedc8ce0d0f6f видалив із відстеження Git 30 145 файлів web-v2/node_modules (Issue #45). package.json/package-lock.json збережено; історичні blobs залишаються в Git history.
- У цьому історичному commit VERSION і release notes не оновлювалися; документацію відновлено в 0.0.1.58.

## ПРАВИЛЬНА НАЗВА: 0.0.1.56
## ОРИГІНАЛЬНА НАЗВА: 0.0.1.55
- Merge commit 6ce64b5d458e863e9a30cf53b334a76f8bb3de49 інтегрував af08c40f709432994933e451021b3c0aba972942 у main; дерево збігається з другим parent, додаткових змін реалізації немає.
- Оригінальна назва дублює 0.0.1.55; правильний документальний номер — 0.0.1.56. SHA та історію не змінено.

## ПРАВИЛЬНА НАЗВА: 0.0.1.55
- `i.0.0.0.7` (Issue #10): введено відео-апробацію. `finalize_job()` тепер переводить усі job у `VIDEO_PENDING_APPROVAL` після збірки відео; попередньо для Telegram надсилається клавіатура затвердження, для web — відображується превʼю та кнопки затвердження/правок/регенерації.
- Додано API-ендпоінти `/api/jobs/{id}/video/approve`, `/api/jobs/{id}/video/revision`, `/api/jobs/{id}/video/regenerate` з валідацією стану та actor-трекінгом.
- `publish_job` явно блокує публікацію для `VIDEO_PENDING_APPROVAL`/`VIDEO_REVISION_REQUESTED`/`VIDEO_APPROVED`.
- `approve_video` виконує послідовні переходи `VIDEO_PENDING_APPROVAL → VIDEO_APPROVED → VIDEO_READY → READY`.
- `regenerate_video` переводить у `ASSEMBLY` для повторного запуску збірки; `_finalize_video_regenerate()` використовує збережені кадри.
- `core/api/job_helpers.py:_prepare_and_dispatch()` — прибрано dead code (дублікатні `if` для `VIDEO_PENDING_APPROVAL`/`VIDEO_REVISION_REQUESTED`).
- `core/models.py:JOB_STATE_TRANSITIONS` — додано `VIDEO_READY → {READY, CANCELLED}`.
- Web UI (`web-v2`): додано статуси `VIDEO_PENDING_APPROVAL`/`VIDEO_REVISION_REQUESTED`/`VIDEO_APPROVED` у `presentation.ts`, video-превʼю та кнопки у `job-detail.component.ts`, методи `approveVideo`/`requestVideoRevision`/`regenerateVideo` у `api.service.ts`.
- Адаптовано тести: `test_api.py`, `test_features.py`, `test_voice_pipeline.py`, `test_image_storyboard_e2e.py` — auto-approve відео перед очікуванням `READY`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.54
- `i.0.0.0.1` (Issue #4): генерацію сценарію винесено з CORE на Text Worker. `core/pipeline.py:generate_script()` тепер ставить `script`-задачу через `_enqueue_script_task()` у `core/api/job_helpers.py`, а виконання LLM відбувається у `execute_script()` у `worker/role_executor.py` (Ollama) через штатний task-result contract.
- Додано lifecycle сценарію в CORE: `SCRIPT_QUEUED → SCRIPT_GENERATING → SCRIPT_PENDING_APPROVAL → SCRIPT_APPROVED`, обробка результату у `_handle_script_result()` (успіх → нормалізація + approval; невдача → retry до `max_retries`, далі `SCRIPT_FAILED`).
- Обробка worker loss/timeout/cancellation для script-задачі: heartbeat timeout ⇒ `task_queue.release` + `prepare_job_safe` requeue; cancel ⇒ `request_cancel` + `discard` + очищення `script_task_id`.
- Оновлено модель `Job` (`script_task_id`, `script_attempt`, `script_error`; замість застарілих revision-chat полів), `regenerate_script`/revision-loop, `prepare_job`. Поле `publish_task_ids`/`publish_attempt`/`publish_error` для Publisher-задач.
- Publisher Worker: `execute_publisher()` у `worker/role_executor.py` тепер запускає платформові адаптери напряму (`LIVE_PUBLISHERS`) або `PUBLISHER_MOCK`; повертає `publication_receipt`-артефакт.
- YouTube publisher: додано `_TokenProvider` із прозорим refresh OAuth-токена при 401 (refresh token/client id/secret з env або integration secret store); розширено `INTEGRATION_SECRET_NAMES` (`youtube_refresh_token`, `youtube_client_id`).
- Додано CORE-side fallback публікації окремої платформи (`_do_publish_single`) та `/api/settings` integrations returns publisher provider matrix через `provider_matrix()`.
- `i.0.0.0.28` (Issue #30): Web UI navigation/localization/accessibility/responsive. Уніфіковано термінологію навігації («Вузли»/«Вузол») у sidebar, header `PAGE_TITLES` та `app.routes.ts`; прибрано сирий `Workers` у dashboard.
- Завершено header route metadata для всіх роутів (queue, published, workflows, brands, operations, alerts, logs, health) з `data-testid` для E2E-перевірки; `data-testid` додано в sidebar nav та publication/token/approve/publish елементи.
- Додано browser E2E: header/sidebar metadata збігається з URL, localization scan (без raw English-міток), collapsed sidebar з icons/tooltips без overflow, loading state резолвиться в контент/error.
- `.github/workflows/browser-e2e.yml`: піднято rate limit для smoke-тестів.
- Оновлено/додано тести: `test_browser_e2e.py`, `test_features.py`, `test_api.py`, `test_role_executor.py`, `test_voice_pipeline.py`, `test_image_storyboard_e2e.py`, `test_publisher_live_adapters.py`, новий `tests/test_publish_task_helpers.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.53
- Реалізовано TTS-пайплайн на Voice Worker (Issue `i.0.0.0.6`): character voice config (provider/voice/language/model/speed) потрапляє у диспетчеризовану voice-задачу через `_tts_task_for()` у `core/api/job_helpers.py`.
- Voice Worker через `execute_role_task` (нові `_resolve_voice_config()` та `synthesize_voice` у `worker/role_executor.py`) генерує реальний audio-артефакт із верифікованим `audio_contract/v1` (provider/voice/language/model/engine/mime_type/size/sha256/text_sha256/duration).
- CORE валідує sha256 контракту та зберігає його як sidecar-артефакт (`audio_contract` у `_persist_tts_contract()`), відхиляючи підроблений payload із невідповідним digest (400).
- Dispatcher фільтрує voice-вузли за `voice_catalog` через `_voice_ready()` (voices/models); `available_worker()` приймає `voice_requirements`.
- Worker анонсує каталог голосів/моделей через нову `voice_catalog()` у `worker/service.py` (env `TTS_VOICES`/`TTS_MODELS` або живий runtime `/voices`); включено в heartbeat і claim.
- Якщо в character config `provider` явно вимкнено (`disabled`/`off`/`false`), стадія TTS чисто пропускається через `_character_voice_enabled()` замість синтезу, який Worker відхилив би.
- Storyboard-генерацію винесено з CORE в асинхронну задачу: `StoryboardService.queue()/handle_result()` у `core/storyboard.py`, CORE лише ставить `storyboard`-задачу; новий `execute_storyboard()` у `worker/role_executor.py` виконує генерацію на Text Worker через Ollama.
- Додано claim/result-обробку `storyboard`-задачі та поле `storyboard_task_id` у `core/models.py`/`core/api/tasks.py`; виправлено порядок ініціалізації `state.py` (executor до store) та проброс executor у `core/pipeline.py`.
- Розширено моделі: `voice_catalog` у `WorkerHeartbeat`/`TaskClaim`; `TaskResult.images`/`artifacts` типізовані як `dict[str, Any]`.
- Додано новий integration-тест `tests/test_voice_pipeline.py` (передача конфігу в voice-задачу, контракт Worker, валідація CORE, відхилення підробки, вибір вузла за каталогом, повний voice e2e) та оновлено `tests/test_role_executor.py`, `tests/test_storyboard.py`, `tests/test_features.py`, `tests/test_api.py`, `tests/test_image_storyboard_e2e.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.52
- `i.0.0.0.27` (Issue #29): Завершено user profile, account management та RBAC UX. Додано profile dropdown в header замість прямої logout-кнопки: окремі дії «Профіль», «Змінити пароль», «Вийти».
- Додано Profile page у `web-v2/src/app/profile/`: логін, роль, перелік дозволених дій та форма зміни пароля (без shell).
- Backend RBAC у `core/app.py`: viewer повністю заблокований від admin mutations (403) через middleware; admin-only для `/api/characters`, `/api/brands`, `/api/workflows`, `/api/system/*`, `/api/settings`, `/api/nodes`; CSRF обовʼязковий для всіх mutation запитів.
- Self-service `/api/session*` (login, logout, change password) дозволено для viewer; logout працює як окрема дія.
- Зміна пароля через `PUT /api/session/password` тепер підтримує будь-якого авторизованого користувача; додано persistent user store (`users.json`) з merge env `USERS_JSON` у `_authenticate_user`.
- Route-level authorization на frontend: `AdminGuard` для `/settings`, `adminOnly` navigation у sidebar (viewer не бачить admin-пунктів).
- System-state guards узгоджені backend+frontend через `PolicyService` (`MAINTENANCE`, `UPDATING`, `EMERGENCY`, `RECOVERING`, `READ_ONLY`); заблоковані дії (create/delete job) disabled з поясненням причини.
- Виправлено DI: `BaseApiService` та `SystemApiService` стали `providedIn: 'root'`; `AdminGuard` — `providedIn: 'root'`, що усуває помилку бутстрапу застосунку.
- Додано RBAC backend-тести (`tests/test_backend_contracts.py`) та Playwright E2E (`web-v2/tests/rbac.spec.ts`): admin/viewer nav, forbidden mutation через API (403) та system-state blocking.
- Автоматична генерація `character_id` (12 символів у нижньому регістрі); `CharacterConfig.id` став опційним; structured delete dependencies та `GET /api/characters/{id}/usage`.
- Перероблено workflow registry: `validate_workflow` повертає структурований результат, force-overwrite, версіювання з `load_version`/`restore_version`, `/form`-схема, structured usage та delete з залежностями.
- Оновлено `core/api/nodes.py` та node registry; `scripts/apply-deployment.py`; webhook Telegram вимкнено за замовчуванням (polling — primary).
- Frontend: `workers` autopolling, роут `/queue`, `scheduled_for` у створенні job, auto-ID characters, unsaved-guard для character detail.

## ПРАВИЛЬНА НАЗВА: 0.0.1.51
- Виправлено TS4111 у `web-v2/src/app/dashboard/dashboard.component.ts`: доступ до властивостей `statusCounts` через дужки замість крапки для індекс-сігнатури.

## ПРАВИЛЬНА НАЗВА: 0.0.1.50
- Виправлено `test_health_check_structure` у `tests/test_bootstrap_wizard.py`: додано `CONFIG_ROOT` у `tmp_path` для уникнення `PermissionError` на CI.
- Виправлено `GitHubActionsTrigger.run` у `scripts/release.py`: `workflow_dispatch` використовує `main` замість commit SHA.

## ПРАВИЛЬНА НАЗВА: 0.0.1.49
- Перероблено Telegram transport: polling (`getUpdates`) став типовим, webhook — legacy; додано exponential backoff, persistent offset з `os.fsync`, `last_error` та `consecutive_failures`.
- Видалено `core/api/telegram.py`; логіка polling перенесена до `adapters/telegram.py`.
- Оновлено `TelegramSetup` у `core/models.py`: `public_url` позначено як legacy.
- Додано `last_error` та `consecutive_failures` у `/api/telegram/status`.
- Видалено `web-v2/src/app/queue/queue.component.ts` та роут `/queue`; черга перенесена у вкладку «Завдання».
- Рефакторинг `settings.component.ts` на секції з новим каталогом `web-v2/src/app/settings/sections/`.
- Додано спільні UI-компоненти стану (`LoadingStateComponent`, `ErrorStateComponent`, `EmptyStateComponent`).
- Оновлено dashboard: null-safe метрики з fallback «Немає даних».
- Перейменовано в бічній панелі: «Операції» → «Алерти».
- Додано 4 Playwright E2E тести для First Run Wizard та unit-тести для Telegram polling.
- Додано `test_bootstrap_wizard.py` для bootstrap wizard.
- Оновлено документацію `README.md`, `agents/README.md`, `telegram/README.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.48
- Додано Telegram approval flow для сценаріїв: callback-хендлери `sc_ok`, `sc_regen`, `sc_edit`, `sc_reject` у `core/app.py`, функції `render_script()`, `script_keyboard()`, `_send_script_approval_to_telegram()` у `core/storyboard_telegram.py` та `core/pipeline.py`.
- Додано Telegram approval flow для відео: callback-хендлери `vid_ok`, `vid_regen`, `vid_edit`, `vid_reject` у `core/app.py`, функції `video_approval_keyboard()`, `send_video_for_approval()`, `approve_video()`, `request_video_revision()`, `regenerate_video()` у `core/pipeline.py` та `core/storyboard_telegram.py`.
- Розширено `JOB_STATE_TRANSITIONS`: додано `VIDEO_READY` до можливих переходів з `VIDEO_APPROVED` у `core/models.py`.
- Оновлено `_prepare_and_dispatch()`: обробка статусів `VIDEO_PENDING_APPROVAL` та `VIDEO_REVISION_REQUESTED` у `core/api/job_helpers.py`.
- Додано тести Telegram approval flow: `tests/test_telegram_approval_flow.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.47
- Виправлено нумерацію версій: commit `7d57408a` мав назву "0.0.1.39" замість "0.0.1.46". Оновлено `VERSION`, `CHANGELOG.md` та release notes.

## ПРАВИЛЬНА НАЗВА: 0.0.1.46
## ОРИГІНАЛЬНА НАЗВА: 0.0.1.39
- Виправлено `handleError` в `api.service.ts`: коректно витягує `detail` з `HttpErrorResponse.error.detail` та зберігає HTTP `status` для подальшої обробки 409 conflicts.
- Додано обробку 409 conflict у `runAction` компонента `job-detail`: при 409 встановлюється `conflict` signal для відображення блоку «Конфлікт версії».
- Додано українські мітки `revision` (Правки) та `reject` (Відхилення) до `actionLabel` в `job-detail.component.ts`.
- Оновлено browser E2E тест `test_script_backend_error_shows_error_and_no_crash`: перевіряється реальний текст помилки з бекенду замість загального «Помилка».
- Додано конфігурацію production build в `angular.json` (`outputHashing`, `optimization`, `extractLicenses`).
- Додано тести для role services: CRUD, recreate, backup→wipe→restore для персонажів/брендів/workflow/jobs.

## ПРАВИЛЬНА НАЗВА: 0.0.1.45
- Видалено тимчасові файли: `error-context.md`, `playwright-report/`, `test-results/.last-run.json`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.44
## ОРИГІНАЛЬНА НАЗВА: 0.0.1.36
- Порожній commit.

## ПРАВИЛЬНА НАЗВА: 0.0.1.43
## ОРИГІНАЛЬНА НАЗВА: 0.0.1.36
- Оновлено `AGENTS.md`: розширено правила версіонування, роботи з Issues та Provider/Adapter Layer.

## ПРАВИЛЬНА НАЗВА: 0.0.1.42
## ОРИГІНАЛЬНА НАЗВА: 0.0.1.42
- Розширено `core/repository.py`: додано операції persistent user data (backfill, migrate, backup, restore).
- Оновлено `db/010_persistent_user_data_backfill.backfill.py`: реалізовано backfill та міграцію persistent user data з deduplication.
- Додано тести `tests/test_backfill.py` та `tests/test_repository.py`.
- Замінено `web-v2/tests/admin.spec.ts` на `web-v2/tests/brands-crud.spec.ts`: CRUD-тест брендів через Playwright.
- Оновлено `scripts/migrate.py` та `scripts/vertep`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.41
## ОРИГІНАЛЬНА НАЗВА: 0.0.1.35
- Відновлено `AGENTS.md` після випадкового видалення (0.0.1.39); видалено `AGENTS.md.tmp`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.40
## ОРИГІНАЛЬНА НАЗВА: tmp
- Тимчасовий commit: створено `AGENTS.md.tmp`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.39
## ОРИГІНАЛЬНА НАЗВА: 0.0.1.34
- Випадково очищено `AGENTS.md` до одного рядка (відновлено в 0.0.1.41).

## ПРАВИЛЬНА НАЗВА: 0.0.1.38
- Додано regression-тест для Telegram creation feedback: помилки вибору персонажа та збереження Job показуються користувачу, а невдалий запит можна повторити.
- Додано browser tests для відображення API-помилки створення Job і автоматичного оновлення списку Job після Telegram creation.
- Задокументовано історичні release notes `0.0.1.35` і `0.0.1.36`; поточний release включає зміни storyboard approval, Backup/Restore та міграції channels.

## ПРАВИЛЬНА НАЗВА: 0.0.1.37
- Виправлено `UnboundLocalError` у `core/persistent_data.py` при повторному запуску `ensure_persistent_user_data()`.
- Розширено storyboard: додано `image_storyboard_task_versions` для відстеження версій завдань, `image_prompt_history` для історії промптів та `send_storyboard_images` для відправки превʼю в Telegram.
- Оновлено `services/backup_service.py`: додано дефолтні команди `pg_dump`/`redis-cli BGSAVE`, змінено логіку restore на роботу з дампами, додано post-restore health check та переведення в EMERGENCY при помилці.
- Додано `BACKUP_PG_RESTORE_CMD` у `deploy/docker-compose.yml`, розширено `migrate` service змінними середовища та volumes.
- Оновлено `.gitignore` та `AGENTS.md`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.36
- Розширено `services/backup_service.py`: retention за віком і кількістю snapshot, налаштовувана команда remote copy та команди dump PostgreSQL/Redis, показ inventory і прогресу restore.
- Додано перевірку стану перед restore, облік помилок і перевірку доступності каталогів після відновлення; у CORE додано endpoints стану системи та прогресу restore.
- Розширено `scripts/restore.sh` підтримкою `.vtbackup` через Backup Service, перевіркою стану системи й доступності CORE після restore; додано параметри backup у `.env.example`.
- Додано тести retention, блокування restore в EMERGENCY, прогресу та додаткових джерел backup.
- До commit включено допоміжні файли `patch_settings.py`, `patch_settings2.py` та `settings.patch`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.35
## ОРИГІНАЛЬНА НАЗВА: 0.0.1.34
- Додано у Web UI показ складу backup, прогресу restore та стану системи; керування кнопками й опитування прогресу відновлення.
- Розширено API service методами читання стану системи та прогресу restore, а `BackupInfo` — полями inventory, retention і remote copy.
- Додано тестовий workflow `workflows/image/test_persist.json` із вузлом `LoadImage`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.34
- Дозакрито Issue #6: негативний тест блокування відео до `image_status == "approved"` та перевірка збереження старих артефактів при `regenerate`; розширено REST-контракт на `images/approve|revision|regenerate`.
- Доповнено Issue #32: вирівняно `docker-compose.yml` під prod (`JOB_ROOT=/data/storage/jobs`, видалено окремий volume `jobs`), додано інтеграційні тести CRUD→recreate→видалення→recreate та backup→wipe→restore для персонажів/брендів/workflow/jobs (295 passed).

## ПРАВИЛЬНА НАЗВА: 0.0.1.33
- Реалізовано Issue #16: завершено Backup/Restore та Backup Node — реальний backup-сервіс із AES-256-GCM шифруванням, retention policy, remote storage hooks, кастомними inventory джерелами, restore progress, system-state gating та post-restore health verification.
- Розширено `services/backup_service.py`: підтримка `BACKUP_SOURCES`, `BACKUP_RETENTION_DAYS`, `BACKUP_MAX_SNAPSHOTS`, `BACKUP_REMOTE_CMD`, `BACKUP_CORE_URL`, `BACKUP_PG_DUMP_CMD`, `BACKUP_REDIS_DUMP_CMD`; додано `/snapshots/{id}/restore/progress` та `/system/status`.
- Оновлено `core/app.py`: додано `/api/system/state` та проксі `/api/system/backups/{snapshot_id}/restore/progress`.
- Оновлено Web UI V2: `SettingsComponent` з inventory, прогрес restore, system-state попередженням, disable кнопок та polling прогресу; розширено `BackupInfo` та API service.
- Оновлено `scripts/restore.sh`: гейти за станом, `.vtbackup` підтримка, post-restore health check.
- Додано тести: retention, emergency block, restore progress, custom sources; усі 312 тестів проходять.

## ПРАВИЛЬНА НАЗВА: 0.0.1.32
- Реалізовано image storyboard для Issue #6: після approval сценарію генерується `StoryboardVersion` із `preview` зображеннями кожної сцени через GPU Worker/ComfyUI (`queue_image_storyboard`), зберігається зв'язок `scene → prompt → artifact → version` (`image_artifact_id`, `image_version`, `image_status`).
- Додано цикл затвердження image storyboard: `POST /api/jobs/{id}/storyboards/images/{approve|revision|regenerate}` з версіонуванням, підтримкою `scene_indexes` та `revision`; `StoryboardService.approve_images` / `request_image_revision` з `409` при застарілій версії.
- Заблоковано перехід до `VIDEO_GENERATION`/`ASSET_GENERATION` до `image_status == "approved"` — `StoryboardService.approve` вимагає попереднього схвалення прев'ю, `job_helpers._prepare_and_dispatch` ставить у чергу генерацію прев'ю та чекає затвердження.
- Розширено Web UI V2 (`job-detail`, `api.service`) та Telegram (`render_storyboard`, `storyboard_keyboard`, `sb_img_*` callbacks) для показу всіх scene previews, `approve` всього storyboard та `revision`/`regenerate` окремих/усіх сцен; версіонування зберігає старі артефакти (`storyboard/v<версія>`).
- Додано E2E сценарій `tests/test_image_storyboard_e2e.py`: `script approved → images generated → revision → regenerated images → storyboard approved → READY`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.31
- Виправлено `TS2488` у перегляді сценарію: типізовано й перевірено масив сцен; додано браузерні тести (пов’язано з Issue #20).
- Видалено старі файли планів після перенесення вимог у GitHub Issues; у `AGENTS.md` визначено правила роботи агентів з Issues.
- Оновлено README та документацію: аудити позначено історичними, застарілий план версіонування замінено посиланням на чинні правила.
- Узгоджено нумерацію з чинною послідовністю `0.0.1.30 → 0.0.1.31`; історичні commit і tags залишено без змін.

## ПРАВИЛЬНА НАЗВА: 0.0.1.30
- Синхронізовано життєвий цикл сценарію та розкадровки: `SCRIPT_*` статуси узгоджено з `presentation.ts` та `job-detail` (approve/revision для сценарію).

## ПРАВИЛЬНА НАЗВА: 0.0.1.29
- Оновлено `core/pipeline.py` (+123/-): покращена логіка підготовки та виконання job pipeline.
- Розширено `core/api/jobs.py` (+48): нові endpoints для керування job.
- Оновлено `core/api/job_helpers.py` (+56/-): покращена логіка допоміжних операцій job.
- Оновлено `core/models.py` (+51/-): розширення моделей даних.
- Оновлено `core/storyboard.py`: покращена логіка storyboard.
- Додано `tests/test_api.py` (+83), `tests/test_features.py` (+60): нові тести для API та функціоналу.
- Додано `tests/job-actions.spec.ts` (+62): Playwright E2E тести для дій job.
- Оновлено `web-v2/src/app/shared/confirm-dialog.component.ts`: покращений confirm dialog.

## ПРАВИЛЬНА НАЗВА: 0.0.1.28
- Розширено `web-v2/src/app/jobs/jobs.component.ts` (+355/-): покращений компонент списку job з новою логікою відображення та взаємодії.
- Оновлено `web-v2/src/app/jobs/job-detail.component.ts` (+154/-): покращений детальний перегляд job.
- Додано `web-v2/src/app/core/presentation.ts` (+49): централізовані presentation-моделі для Web UI.
- Оновлено `web-v2/src/app/dashboard/dashboard.component.ts` (+32/-): покращений dashboard.
- Оновлено `web-v2/src/app/layout/sidebar.component.ts` (+7/-): покращена навігація.
- Додано документацію: `docs/PROJECT_CONCEPT_COMPLETION_PLAN_UK.md` (+234), `docs/PROJECT_CONCEPT_COMPLETION_PLAN_UK_2.md` (+205), `docs/PROJECT_CONCEPT_COMPLETION_PLAN_UK_3.md` (+181), `docs/PROJECT_small_COMPLETION_PLAN_UK_2.md` (+563), `docs/PROJECT_small_COMPLETION_PLAN_UK_3.md` (+203).

## ПРАВИЛЬНА НАЗВА: 0.0.1.27
- Додано модуль `presentation.ts`: централізовані мітки статусів (`statusLabel`), ролей (`roleLabel`), груп статусів (`inStatusGroup`), станів дій (`jobActionAllowed`).
- Збагачено контекст вузлів у API: `/api/nodes` та `/api/nodes/{id}` повертають `modules`, `services`, `capability_backends`.
- Додано показ офлайн-зареєстрованих вузлів у списку worker-ів зі статусом OFFLINE.
- Виправлено пошук вузла за `node_id` або `node_name` у `control_node`.
- Локалізовано Web UI V2: ролі вузлів, статуси джобів, статуси вузлів через централізовані мітки.
- Перейменовано розділ «Воркери» → «Вузли» у sidebar та workers.
- Додано фільтр за групами статусів (активні/в черзі/очікують/завершені/помилки) у список джобів.
- Розширено пошук джобів: пошук по темі (topic) крім ID.
- Зроблено карточки статистики «Активні завдання» та «Завдання в черзі» на Dashboard клікабельними посиланнями.
- Додано секцію «Движки модулів» (capability backends) в деталях вузла.
- Додано керування ролями жмого вузла (node roles) для core-вузла в деталях вузла.
- Переведено форматування дат на єдиний `VertepDatePipe` у Alerts, Workers, Worker Detail, Settings, Queue.
- Додано моделі `StoryboardVersion`, `StoryboardScene`, `NodeUpdateState` до фронтенду.
- Додано API сторібордів (`approveStoryboard`, `rejectStoryboard`, `regenerateStoryboard`).
- Виправлено E2E тести: `exact=True` для навігаційних посилань, CSS-селектор для Workers, видалення ручного runner.

## ПРАВИЛЬНА НАЗВА: 0.0.1.26
- Додано модуль сторібордів: `StoryboardService`, `StoryboardConflict`, генерація промптів через LLM, рендеринг у Telegram з inline-клавіатурою, REST API `/api/storyboards`.
- Розширено `JobStatus` новими станами: `STORYBOARD_QUEUED`, `STORYBOARD_GENERATING`, `STORYBOARD_PENDING_APPROVAL`, `STORYBOARD_REVISION_REQUESTED`.
- Перероблено `pipeline.prepare_job`: затверджений сторіборд використовується як сценарій без повторної генерації LLM, нормалізація викликається до початку циклу ретраїв.
- Переведено Web UI V2 маршрути на lazy-завантаження (`loadComponent`) для зменшення первинного бандлу.
- Додано компонент Setup (`setup.component`) з моделями `SetupStatus`, `SetupHealth`, `SetupCompleteResult`.
- Виправлено реактивність Workers: `loading` замінено на `loading()` signal для коректного оновлення DOM.
- Покращено Brands: додано обробник `channelChanged` для оновлення списку каналів після зміни.
- Додано `description` до `BackupInfo`, розширено моделі Update Center.
- Інтегровано `ToastService` та `ConfirmService` у Settings для зворотного зв'язку користувача.
- Додано змінні середовища для сторібордів: `OLLAMA_STORYBOARD_MODEL`, `OLLAMA_STORYBOARD_TIMEOUT`, `OLLAMA_STORYBOARD_MAX_RETRIES`, `STORYBOARD_TARGET_DURATION`.
- Покращено Browser E2E тести: додано стандартний мок `/api/status`, нові тести для сторібордів та setup.
- Додано unit-тести сторібордів (`test_storyboard.py`).
- Оновлено план завершення Web UI V2.

## ПРАВИЛЬНА НАЗВА: 0.0.1.25
- Видалено `test_web_ui_contracts.py` з git tracking: файл потребує локального CONFIG_ROOT і ADMIN_PASSWORD, несумісний з CI без додаткового налаштування.

## ПРАВИЛЬНА НАЗВА: 0.0.1.24
- Виправлено contract tests для CI: додано `auth=_auth()` для endpoint що потребують авторизації при наявності `ADMIN_PASSWORD`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.23
- Типізовано `NodeDetail.hardware` та `NodeDetail.runtime` через `WorkerHardware`/`WorkerRuntime` замість `Record<string, unknown>`.
- Розширено `NodeAction.action` regex: додано `update`, `rotate`, `revoke`.
- Додано state guards для Worker controls (`availableActions` computed): drain/resume/quarantine/disable/enable/restart/update залежно від статусу вузла.
- Покращено Roles deployment progress: `RolesDeploymentState`/`RolesUpdateResponse` моделі, polling після save, показ services per role, deployment error/status у Settings.
- Додано contract tests для V2C-401–V2C-404: registration token TTL, node detail hardware, worker actions, roles deployment shape.
- Додано Browser E2E тести для worker wizard, worker detail hardware/actions, settings roles deployment status.
- Оновлено план завершення Web UI V2: V2C-401–V2C-404 позначено DONE.

## ПРАВИЛЬНА НАЗВА: 0.0.1.22
- Відновлено складання Web UI V2: компонент Logs тепер входить до Git і підключений до реального `GET /api/logs` із фільтрами та станами завантаження, помилки й порожнього результату.
- Уточнено TypeScript-модель запису логу відповідно до фактичного backend contract.
- Усунуто неоднозначність Browser E2E для версій Update Center за допомогою стабільних `data-testid` без послаблення перевірки значень.
- Додано актуальний план завершення Web UI V2 на основі аудиту commit `3255a7a5` із чесними статусами, залежностями та acceptance criteria.

## ПРАВИЛЬНА НАЗВА: 0.0.1.21
- Реалізовано Settings V2 секції: Сховище секретів (V2-501), Моделі Ollama (V2-502), Центр оновлень з rolling update та canary (V2-503), Бекапи/відновлення (V2-504), Інтеграції та сертифікати (V2-505).
- Додано API методи: secrets CRUD, models pull/delete, update check/install/restart/readiness/rolling, backups list/create/restore, integrations status, certificates renew.
- Розширено моделі: SecretStatus, IntegrationStatus, ModelInfo, BackupInfo, UpdateReadiness, RollingStatus.
- Всі 258 unit-тестів та 13 browser E2E тестів проходять.

## ПРАВИЛЬНА НАЗВА: 0.0.1.20
- Створено компонент Job Detail: перегляд усіх полів Job (ID, тема, статус, пріоритет, дата, персонаж, workflow, scenes, artifacts, історія подій).
- Додано кнопку "Редагувати" у Job Detail: зміна теми, пріоритету, workflow; кнопку "Видалити" з confirm-діалогом.
- Додано `VertepDatePipe` — єдиний формат дати `дд.мм.рррр год:хв` для всього Web UI.
- Виправлено Dashboard статуси завдань: підрахунок з реальних jobs через централізовані `JOB_STATUS_GROUPS`.
- Покращено Dashboard "Архітектура системи": показує CORE + модулі (LLM, TTS, GPU, FFmpeg, Telegram) + Worker nodes з ролями та capabilities.
- Додано real-time ресурси (CPU, RAM, Disk) через `psutil` у `/api/status`; Dashboard показує "Недоступно" замість 0% при відсутності даних.
- Замінено raw JSON у Settings → Система на user-friendly таблицю з state, версією, компонентами, кнопкою "Показати технічні деталі".
- Додано 8 нових browser E2E тестів для перевірки Job Detail, статусового підрахунку, ресурсів, System settings, версії update subsystem, архітектури.

## ПРАВИЛЬНА НАЗВА: 0.0.1.19
- Виправлено оновлення Dashboard, Jobs, Characters і Settings у zoneless Angular: асинхронний UI state переведено на `signal()`, тому дані після HTTP-відповідей гарантовано відображаються в DOM.
- Системний ідентифікатор нового персонажа тепер генерується автоматично, залишається незмінним під час редагування та недоступний для ручної зміни.
- Відновлено empty state списку завдань і відображення `providers` та статусу оновлення у Settings; вилучено тимчасові `[DIAG]` логи.
- Уточнено Browser E2E locator кнопки редагування персонажа та додано перевірку відсутності JavaScript-помилок у Settings.

## ПРАВИЛЬНА НАЗВА: 0.0.1.18
- Додано діагностичні `console.log` у `ApiService`, `Dashboard` і `main.ts` для трасування даних між HTTP request і component state.
- Оновлено `tests/test_browser_e2e.py` під фактичний Web UI V2: тести використовують Angular routes `/`, `/jobs`, `/workers`, `/characters`, `/settings` та `data-testid` селектори; видалено залежність від застарілих V1 елементів `#nav button[data-panel=...]`, `#health`, `#jobs`, `#characters` тощо.
- Додано `data-testid` у V2 компоненти (`dashboard`, `jobs`, `workers`, `characters`, `settings`) для стабільних E2E селекторів.
- Видалено/адаптовано тестовий сценарії, що перевіряли відсутні у V2 сторінки Queue/Brands/Updates; збережено перевірки empty state, forms, navigation та settings backends.

## ПРАВИЛЬНА НАЗВА: 0.0.1.17
- Виправлено API contract V2: `api.service.ts` тепер нормалізує відповіді backend під фактичні поля — `job_id` → `id` для jobs, `workers` завжди масив, `load: 0` як fallback.
- Оновлено `SystemStatus` у V2: додано поля `version`, `ollama`, `update`, `workers` щоб відповідали чинному `/api/status`.
- Виправлено Dashboard: секція ресурсів показує «Дані про ресурси недоступні» якщо backend не повертає `resources`; додано null-guards.
- Виправлено Settings: додано `timeout(10000)` і `take(1)` щоб уникнути нескінченного loading; `backendSlots()` коректно обробляє відсутні `providers`.
- Виправлено Workers: фільтрація за `node_name`/`node_id` тепер безпечна при null значеннях.

## ПРАВИЛЬНА НАЗВА: 0.0.1.16
- Додано `POST /api/characters` у `core/api/resources.py` для створення персонажів; раніше фронтенд отримував 405 при спробі створити нового персонажа.
- Виправлено синхронізацію версії: `/api/status.update.current_version` тепер завжди дорівнює `/api/status.version` через `application_version()` у `core/update_manager.py`.
- Додано поле `version` до `SystemStatus` у `web-v2/src/app/core/models.ts` для передачі версії runtime у Web UI.
- Виправлено V2 render-path: додано null-guards у `jobs.component.ts` та `characters.component.ts` при пошуку, щоб відсутні `id`/`name` не ламали вкладки.
- Оновлено sidebar: замість хардкодного `Vertep Admin v2` тепер показує `Vertep v<runtime_version>` з `/api/status`; при недоступності API показує `...`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.15
- Покращено команди `vertep start`, `vertep stop`, `vertep restart` у `scripts/vertep`: перевірка exit code Docker Compose, показ активних контейнерів перед зупинкою, health-check циклом до 60 с після запуску з прогресом, `docker compose ps` після старту і зупинки, `[ПОМИЛКА]`/`[УВАГА]` при збоях.
- Виправлено `tests/test_update_security.py` і `tests/test_local_contracts.py`: виклики `read_text()` для `scripts/vertep` доповнено `encoding="utf-8"` щоб уникнути `UnicodeDecodeError` на Windows; оновлено assert під новий текст повідомлення запуску.
- Розширено `Content-Security-Policy` у `core/app.py`: додано `img-src 'self' data:` щоб уникнути блокування inline-SVG favicon із `web/index.html` (CSP `default-src 'self'` інакше забороняє `data:` URI для зображень).

## ПРАВИЛЬНА НАЗВА: 0.0.1.14
- Розширено `Content-Security-Policy` у `core/app.py`: додано `img-src 'self' data:` щоб уникнути блокування inline-SVG favicon із `web/index.html` (CSP `default-src 'self'` інакше забороняє `data:` URI для зображень).

## ПРАВИЛЬНА НАЗВА: 0.0.1.13
- Видалено CDN `cdn.tailwindcss.com` та inline `tailwind.config` з `web-v2/src/index.html`; Tailwind CSS 4 працює виключно через локальний PostCSS build.
- Виправлено `web-v2/src/styles.css`: замінено `@tailwind` директиви на `@import "tailwindcss"` (Tailwind 4 синтаксис), додано `@theme` з кастомними кольорами Vertep.
- Виправлено `app.component.ts`: замінено пряме монтування `LayoutComponent` на `<router-outlet>`, що відновлює роботу Angular Router і `AuthGuard`.
- Виправлено `AuthGuard`: використовує `getSession()` замість `getStatus()` для перевірки авторизації.
- Виправлено `ConfirmService`: логіка `confirm()` переписана через коректний `Observable` lifecycle — підписники тепер отримують значення.
- Переписано `ConfirmDialogComponent`: підключається до `ConfirmService.open$`, рендериться через `@if`, підтримує dark mode.
- Додано `SidebarService` з Angular signal для керування станом collapse sidebar.
- Додано `ThemeService` з `localStorage` persistence, ініціалізацією до рендеру та `dark` класом на `<html>`.
- Оновлено `SidebarComponent`: підтримує collapse (`w-64`/`w-16`), mobile overlay, `routerLinkActive`, dark mode.
- Оновлено `HeaderComponent`: toggle sidebar, dark mode toggle, system state badge (оновлюється кожні 30 с), коректне визначення title за URL, logout.
- Оновлено `LayoutComponent`: підключено `SidebarService`, `ConfirmDialogComponent`, mobile backdrop.
- Додано wildcard route `{ path: '**', redirectTo: '' }` в `app.routes.ts`.
- Розширено Playwright smoke tests: перевірка відсутності CDN, відсутності `NG04002`/`ReferenceError` у консолі, перевірка всіх маршрутів.

## ПРАВИЛЬНА НАЗВА: 0.0.1.12
- Винесено спільні допоміжні функції job у `core/api/job_helpers.py`, маршрути керування job — у `core/api/jobs.py`, обробку task — у `core/api/tasks.py`, керування worker — у `core/api/workers.py`.
- Винесено маршрути реєстрації та керування вузлами у `core/api/nodes.py`, а перевірки стану, метрики, сповіщення, журнали та обслуговування — у `core/api/observability.py`.
- Додано заготовки модулів `core/api/system.py` і `core/api/telegram.py` та `TelegramServiceHolder` у `core/state.py`; робочі системні й Telegram маршрути та життєвий цикл сервісу залишаються у `core/app.py`.
- Додано документацію рефакторингу `docs/refactoring/large-files-refactoring.md` з картою модулів і описом життєвого циклу Telegram.
- Відновлено сумісність публічних імпортів `core.app`, збережено поведінку маршрутів вузлів і моніторингу та усунуто дублювання маршрутів; додано перевірки унікальності API-маршрутів і переходу вузла в `DRAINING`.
- Об’єднано незакомічені етапи рефакторингу в одну версію `0.0.1.12`; узгоджено `VERSION`, `CHANGELOG.md` та нотатки релізу.

## ПРАВИЛЬНА НАЗВА: 0.0.1.11
- Продовжено рефакторинг `core/app.py`: винесено first-run/setup домен у `core/api/setup.py` (3 endpointe: `/api/setup`, `/api/setup/health`, `/api/setup/complete`) разом із хелпером `_validate_ai_backend`. Додано re-export `first_run_complete`/`_validate_ai_backend` у `core.app` для збереження публічного контракту. `app.py` зменшено до ~2159 рядків. API-контракт та тести незмінні: 256 passed, 9 skipped.

## ПРАВИЛЬНА НАЗВА: 0.0.1.10
- Продовжено рефакторинг `core/app.py`: винесено домен керування моделями у `core/api/models.py` (5 endpointe: `/api/models/text`, `/api/models/text/pull`, `/api/models/text/{model}`, `/api/models/voices`, `/api/models/voices/synthesize`). `app.py` зменшено до ~2283 рядків. API-контракт та тести незмінні: 256 passed, 9 skipped.

## ПРАВИЛЬНА НАЗВА: 0.0.1.9
- Розпочато системний рефакторинг великих файлів. `core/app.py` зменшено з 2576 до ~2320 рядків шляхом винесення доменів у окремі модулі без зміни API-контракту та публічних імпортів:
  - `core/security.py` — шар автентифікації/авторизації (хелпери `_hash_secret`, авторизації Web UI); пере-експортований у `app.py`.
  - `core/state.py` — спільний mutable-стан (`store`, `executor`, `task_queue`, `workflow_registry`, `request_windows`, `result_locks`, telegram pending dicts); пере-експортований у `app.py`.
  - `core/api/workflows.py` — роутер CRUD `/api/workflows` (4 endpointe).
  - `core/api/resources.py` — роутер characters/brands/channels (13 endpointe).
  - `core/api/settings.py` — роутер settings/integrations/logo (7 endpointe).
- Поведінка та URL незмінні (перевірено: 101 маршрут, жодного відсутнього). Циклічних імпортів немає. Тести: 256 passed, 9 skipped.

## ПРАВИЛЬНА НАЗВА: 0.0.1.8
- Виправлено URL у browser-e2e тестах: додано `V1_URL` з суфіксом `/v1` для всіх переходів `page.goto()`, оскільки Web UI v2 тепер за замовчуванням на `/`, а класичний v1 — на `/v1`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.7
- Виправлено падіння `core` при старті в Docker: у `Dockerfile` додано `COPY publishers publishers`. Раніше пакет `publishers` не потрапляв в образ, але `core/app.py` → `core/pipeline.py` → `adapters/providers/__init__.py` → `compute_backends.py`/`video_engines.py` мають безумовний імпорт `from publishers.transport import HttpTransport`, що викликало `ModuleNotFoundError: No module named 'publishers'` і аварійний вихід контейнера `vertep-core-1`.
- Оновлено версії GitHub Actions у всіх workflows: `actions/checkout` → v7, `actions/setup-python` → v7, `actions/upload-artifact` → v7, `actions/download-artifact` → v8.
- У `.github/workflows/browser-e2e.yml` додано крок збірки Angular фронтенду (`setup-node@v4`, Node 24, `npm ci && npm run build`) до запуску E2E-смоук-тестів, що усуває залежність від скомпільованої збірки в репозиторії.
- У `ci.yml` і `release.yml` для артефактів кваліфікації змінено `if-no-files-found: error` → `warn`.
- У `scripts/qualify-release.py` обгорнуто три оголені виклики `.read_text()` (для `deploy/docker-compose.yml`, `bootstrap.sh`, `deploy/proxy.conf`) у `try/except OSError`, щоб перевірка не падала з необробленим винятком за відсутності файла.

## ПРАВИЛЬНА НАЗВА: 0.0.1.6
- Виправлено монтування Web UI v2 у `core/app.py`: v2-маунт тепер виконується лише за наявності скомпільованої збірки Angular (`web-v2/dist`); інакше з кореня сервується класична v1. Раніше `web-v2/dist/` було закомічено в git, що маскувало жорстку залежність імпорту `core.app` від статичних файлів. Після виключення build-артефактів з трекінгу імпорт падав у CI з `RuntimeError: Directory 'web-v2/dist/vertep-admin-v2' does not exist`, що блокувало збирання тестів (`pytest`).

## ПРАВИЛЬНА НАЗВА: 0.0.1.5
- Впроваджено Provider / Adapter Layer (фази 1–6 open-source аудиту): формалізовані інтерфейси та лазливий registry `providers` у `adapters/providers/`.
- Переведено `core/pipeline.py`, `core/script_agent.py`, `worker/service.py`, `worker/role_executor.py` на `providers.*` та абстрактні інтерфейси; ffmpeg-збірку через `engine.render()` у `finalize_job`.
- Додано LLM-клієнти Ollama та OpenAI-сумісний (`adapters/llm_clients.py`, `VERTEP_LLM_PROVIDER`).
- Додано open-source TTS-движки Piper та Kokoro (`adapters/providers/tts_backends.py`, `TTS_PROVIDER`).
- Створено live Publisher-адаптери YouTube/TikTok/Facebook/Instagram/Threads на транспортному шарі (`publishers/base.py`, `publishers/transport.py`, `LIVE_PUBLISHERS`), інтегровано через `providers.publisher()`.
- Додано опційний ComfyUI-Distributed compute (`ComfyUIDistributedProvider`) з fallback на `vertep-worker`.
- Додано VideoEngine: `native` (FFmpeg) за замовчуванням, опційні `money-printer` / `shortgpt` (`VERTEP_VIDEO_ENGINE`).
- Додано `provider_matrix()` та інтегровано в `/api/status` (поле `providers`).
- Web UI v2 тепер за замовчуванням на `/`, класичний v1 на `/v1` (SPA-fallback та перемикач у header).
- У Налаштуваннях додано панель «Движки обробки (backends)».
- Оновлено `AGENTS.md` (розділ 28), `README.md`, `.env.example`; додано `docs/architecture/open-source-audit.md`.
- Додано `web-v2/dist/` та `web-v2/.angular/` до `.gitignore` і прибрано build-артефакти з git-трекінгу.
- Додано тести: `test_providers.py`, `test_llm_tts_providers.py`, `test_publisher_live_adapters.py`, `test_compute_distributed.py`, `test_video_engines.py`, `test_provider_matrix.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.4
- Виправлено кореневий `.gitignore`: шаблон `jobs/` був змінений на `/jobs/`, бо він необґрунтовано ігнорував `web-v2/src/app/jobs/` на будь-якій глибині, через що `jobs.component.ts` не потрапляв у git і `ng build` падав з `TS2307: Cannot find module './jobs/jobs.component'` (код 1).

## ПРАВИЛЬНА НАЗВА: 0.0.1.3
- Оновлено Node-образ у `web-v2` етапі `Dockerfile` з `node:20-slim` на `node:24-slim`: Angular CLI v22 вимагає Node.js ≥ v22.22.3 / v24.15.0, через що `ng build` завершувався з кодом 3 і збірка образу `core` падала.

## ПРАВИЛЬНА НАЗВА: 0.0.1.2
- Додано `.dockerignore` з виключенням `**/node_modules`: раніше крок `COPY web-v2/ .` перезаписував свіжі node_modules від `npm ci` на закомічені з Windows, через що `ng` втрачав exec-біт і збірка образу `core` падала з `Permission denied` (код 127).
- Додано `node_modules/` та `web-v2/node_modules/` до `.gitignore`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.1
- Виправлено тест `tests/test_release.py::test_runtime_version_comes_from_version_file`, який жорстко очікував префікс версії `0.0.0.` і блокував release workflow після переходу на нову послідовність версій `0.0.1.x`.

## ПРАВИЛЬНА НАЗВА: 0.0.1.0
- Переведено збірку образу на багатоетапний `Dockerfile`: додано окремий `web-v2` Node-етап з `npm ci` та `npm run build`.
- Змонтовано статичний Web UI v2 (Angular) за шляхом `/admin` у `core/app.py`.
- Додано спільний модуль атомарного запису файлів `core/atomic_write.py` та переведено `core/update_manager.py` на `atomic_write_json`.
- Додано автентифікацію Web UI: `AuthGuard`, сторінку входу `login`, класовий `AuthInterceptor` з редиректом на `/login` за відповіді 401, новий `api.service` замість `vertep-api.service`.
- Додано сервіси `toast` і `confirm`, i18n-пайп `uk`, компоненти `confirm-dialog` та `toast-container`.
- Оновлено маршрутизацію (`canActivate`, title сторінок) та провайдерів у `app.config.ts`.
- Реалізовано CRUD персонажів: створення, оновлення та видалення.
- Оновлено `web-v2/package.json` (додано `@playwright/test`, скрипти `build`/`start`/`test:e2e`), `web-v2/angular.json` (serve) та `web-v2/postcss.config.js` (`@tailwindcss/postcss`).
- Додано Playwright e2e тести для Web UI.

## ПРАВИЛЬНА НАЗВА: 0.0.0.99
- Додано Web UI v2 на Angular: каркас застосунку, роутинг, layout зі sidebar/header, сторінки Dashboard, Jobs, Workers, Characters, Settings.
- Додано API-сервіс, auth interceptor та моделі даних (Character, Worker тощо).
- Оновлено release workflow.

## ПРАВИЛЬНА НАЗВА: 0.0.0.98
- Виправлено Web UI Dashboard: додано favicon, прибрано залежність від `/api/settings/logo` (404), версія тепер завантажується з `/api/status` замість хардкоду `v1.3.0`.
- Виправлено навігацію Sidebar: усі пункти мають унікальний `data-panel`, додано відсутні панелі (`characters`, `brands`, `workflows`, `queue`, `errors`), замінено `<a>` на `<button>`.
- Виправлено `refresh()`: переписано на `Promise.allSettled`, додано null-guards для DOM-операцій, один помилковий widget не блокує весь Dashboard.
- Виправлено `insertAdjacentHTML` null error: додано перевірки перед динамічними вставками.
- Виправлено дублікати `id` у HTML: унікалізовано форми та діалоги.
- Додано `#health` елемент у header, заповнюється станом Core з `/api/status`.
- Виправлено release-систему: додано `gh_run`, `gh_run_json`, `verify_release`, `orchestrate_release` у `scripts/release.py`.
- Оновлено `.github/workflows/release.yml`: додано step генерації `qualification.json` через `scripts/qualify-release.py`.
- Відновлено проходження `tests/test_browser_e2e.py`: 9 passed.
- Відновлено проходження `tests/test_release.py`: 20 passed.

## ПРАВИЛЬНА НАЗВА: 0.0.0.97
- Виправлено Web UI Dashboard відповідно до затвердженого референсу:
- Виправлено критичну JS-помилку `Cannot set properties of null (setting 'onclick')` — замінено `$("#nav").onclick` на event delegation.
- Виправлено `Assignment to constant variable` — `const renderDashboard` → `let`.
- Вилучено 48 дублікатів `id` у HTML (видалено 5 дубльованих діалогів).
- Sidebar: одна вертикальна колонка, фіксована ширина, вертикальний скрол, без горизонтального overflow.
- Палітра: видалено бежево-кремову, додано холодний нейтральний світлий фон (#F8FAFC), білі картки, зелений primary (#10B981).
- Додано CSS design tokens (--bg-page, --bg-surface, --primary, --success, --info, --warning, --danger, --purple тощо).
- Header: Dashboard/Огляд ліворуч, статус/нотифікації/допомога/профіль праворуч.
- KPI: 6 карток (Воркери, Активні завдання, Завдань у черзі, Навантаження, GPU, Стан).
- Architecture: CORE + 6 груп вузлів з онлайн-лічильниками.
- Job Status: donut chart + легенда.
- Resources: CPU/RAM/Диск progress bars без бежевих відтінків.
- Workers table: 8 колонок, pill-статуси, контекстне меню.
- Right Sidebar: System State, Recent Activity, Quick Actions, License.
- Responsive: брейкпойнти 1320/1100/760px.
- Виправлено `scripts/release.py`: додано повну оркестрацію `реліз` (`--release`): пуш при брудному дереві, `gh workflow run`, polling очікування, верифікація tag/release/артефактів.
- Додано тести для `реліз`: пуш→workflow, чисте дерево, failed workflow, verify_release з dereferencing annotated tag.

## ПРАВИЛЬНА НАЗВА: 0.0.0.96
- Виправлено `scripts/release.py`: `release_changelog()` тепер створює блоки у форматі `## ПРАВИЛЬНА НАЗВА: <версія>` замість `## <версія> — <дата>`.
- Додано remote tag discovery через `git ls-remote --tags origin` у `known_versions()`.
- Додано push до `main` у `scripts/release.py` після створення commit, з перевіркою SHA.
- Видалено параметр `--title` з `scripts/release.py`: commit subject тепер лише `<VERSION>`.
- Зроблено `git fetch --tags origin` необов'язковим у `prepare_release()`.
- Спрощено формат `releases/<VERSION>.md`: лише `# Vertep <VERSION>` та український опис змін.
- Виправлено `check_release()` у `scripts/release.py`: перевіряє перший рядок `releases/<VERSION>.md` окремо від решти вмісту.
- Додано `errors="replace"` до subprocess для коректної роботи з кирилицею в PowerShell.
- Виключено `tests/test_browser_e2e.py` з перевірок у `prepare_release()` та workflow (AGENTS.md §21: `ERR_CONNECTION_REFUSED` допустимий).
- Додано тести для нових форматів CHANGELOG, release notes та read-only `--check`.
- Оновлено `README.md`: прибрано `--title`, оновлено інструкції щодо `release.py`.
- Оновлено `.kilo/rules/release-rules.md`: формат коміту `<version>` замість `<version> — <description>`, додано push у `main` у `release.py`.
- Оновлено `AGENTS.md` розділ 3: формалізовано команди `пуш` та `реліз`, їхнішні алгоритми та обмеження.

## ПРАВИЛЬНА НАЗВА: 0.0.0.95
- Додано новий Dashboard за технічним завданням: 3-колоночна структура, світла мінімалістична тема, лівий sidebar з навігацією, центральна область з KPI/архітектурою/ресурсами/таблицею воркерів, правий sidebar з активністю/швидкими діями/ліцензією.
- Додано KPI-картки: Воркери, Активні завдання, Завдань у черзі, Навантаження системи, Використання GPU.
- Додано блок Архітектура системи з CORE + групами вузлів (GPU/Text/Voice/Publisher/Backup/Monitoring) та фільтрацією.
- Додано donut chart статусів завдань, прогрес-бари ресурсів (CPU/RAM/Диск), таблицю Worker з контекстним меню `⋮`.
- Додано детальні widgets для режимів Maintenance/Update на Dashboard.
- Додано profile dropdown, notification dropdown, help button.
- Додано підтримку логотипу: завантаження через Settings, серверне збереження через `/api/settings/logo`.
- Додано повне контекстне меню Worker: Відкрити, Drain, Disable, Restart Service, Update, Health Check, View Logs, Remove.
- Додано фільтрацію архітектури за роллю та статусом (Offline/Error) з автопереходом на Workers.
- Розширено `/api/nodes/{node_id}/actions`: додано дії `disable`, `enable`, `restart`, `update`, `logs`.
- Розширено `/api/logs` фільтром `node_name`.
- Додано `/api/settings/logo` GET/PUT/DELETE для збереження логотипу dashboard.
- Оновлено `/api/system/license` проксіювання.
- Оновлено UI логіку: real-time оновлення, skeleton loading, empty/error states, адаптивність.

## ПРАВИЛЬНА НАЗВА: 0.0.0.94
- Виправлено логіку створення релізу

## ПРАВИЛЬНА НАЗВА: 0.0.0.93
- Виправлено логіку створення релізу
- нові правила агентам

## ПРАВИЛЬНА НАЗВА: 0.0.0.92
- Виправлено логіку створення релізу
- нові правила агентам

## ПРАВИЛЬНА НАЗВА: 0.0.0.91
- Виправлено логіку створення релізу

## ПРАВИЛЬНА НАЗВА: 0.0.0.90
- Додано привілейовану дію перезапуску сервера в адміністративній панелі та забезпечено автоматичне відтворення кожного активного сервісу ролі Core при оновленні, залишаючи PostgreSQL і Redis запущеними.
- Додано український п'ятиетапний вигляд оновлення з живим відображенням прогресу у відсотках, читабельними повідомленнями поточного кроку, обробкою тимчасового перезапуску та автоматичним оновленням сторінки після успіху.
- Збережено детальний прогрес, генерований workflow оновлення хоста, в кінцевій історії оновлень та додано покриття API, executor, контракту та браузера для операцій перезапуску.
- Виправлено `scripts/release.py`: коміт релізу тепер має бути просто `<версія>`, без дефісу та опису. Оновлено валідацію `check_release()`.
- Постійне зберігання налаштувань Telegram: `TELEGRAM_ALLOWED_CHAT_IDS` та `TELEGRAM_ADMIN_CHAT_IDS` тепер зберігаються в `config/telegram-settings.json` з permissions `0600` замість `os.environ`, що запобігає втраті налаштувань після перезапуску.
- Додано можливість вибору персонажа у Telegram: після надсилання теми користувач спочатку обирає бренд, а потім персонажа. Задача створюється лише після вибору персонажа. Якщо персонажів немає, використовується персонаж за замовчуванням.
- Приховано токен Telegram Bot у Web UI: поле вводу токену тепер відображає `••••••` коли токен вже налаштований.
- Додано індикатор черги ролей у Web UI: коли `deployment-request.json` створено, відображається статус "Заявка в черзі на застосування ролей...".

## ПРАВИЛЬНА НАЗВА: 0.0.0.89
- Додано `AGENTS.md` — єдине правило для агентів проєкту: мова, версіонування, архітектура, сценарний агент, ComfyUI executor, FFmpeg пайплайн, Bootstrap/First Run Wizard, Safe Update System, тестування, безпека.
- Реалізовано ComfyUI executor у `worker/role_executor.py`: додано `execute_image()`/`execute_video()`, зареєстровано в `EXECUTORS`/`ROLE_TASKS`.
- Уніфіковано `worker/service.py`: тепер всі задачі викликаються через `execute_role_task()`, включаючи `image`/`video`.
- Створено `core/script_agent.py` — багатоступінчастий сценарний агент: структура → плани сцен → деталізація кожної сцени.
- Оновлено `core/pipeline.py`: переведено на `ScriptAgent`, передача конфігу персонажа, fallback на перегенерацію окремої сцени.
- Оновлено `tests/test_features.py`: замінено `LLMAdapter` на `ScriptAgent` у monkeypatch.
- Додано сценарний агент в `AGENTS.md`: багатоступінчаста генерація, fallback, нормалізація через `ScriptDocument`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.88
- Додано `AGENTS.md` — єдине правило для агентів проєкту: мова, версіонування, архітектура, сценарний агент, ComfyUI executor, FFmpeg пайплайн, Bootstrap/First Run Wizard, Safe Update System, тестування, безпека.
- Реалізовано ComfyUI executor у `worker/role_executor.py`: додано `execute_image()`/`execute_video()`, зареєстровано в `EXECUTORS`/`ROLE_TASKS`.
- Уніфіковано `worker/service.py`: тепер всі задачі викликаються через `execute_role_task()`, включаючи `image`/`video`.
- Створено `core/script_agent.py` — багатоступінчастий сценарний агент: структура → плани сцен → деталізація кожної сцени.
- Оновлено `core/pipeline.py`: переведено на `ScriptAgent`, передача конфігу персонажа, fallback на перегенерацію окремої сцени.
- Оновлено `tests/test_features.py`: замінено `LLMAdapter` на `ScriptAgent` у monkeypatch.
- Додано сценарний агент в `AGENTS.md`: багатоступінчаста генерація, fallback, нормалізація через `ScriptDocument`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.87
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.87 — Виправлення бренду, Telegram статусу, конструктор сценарію
- Виправлено збереження бренду: видалено неіснуючий елемент `brand-channels` з тіла PUT-запиту, через який збереження падало.
- Виправлено перевірку Telegram: `checkTelegramBot()` тепер показує реальний статус polling (`running` / `error` / `stopped`) замість фіксованого `RUNNING`.
- Замінено raw JSON textarea сценарію на дружній конструктор сцен: поля для заголовка, опису, хештегів, озвучення, список сцен з можливістю додавати/видаляти.
- Виправлено поведінку журналу оновлення: стан `<details>` тепер зберігається між оновленням snapshot.

## ПРАВИЛЬНА НАЗВА: 0.0.0.86
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.85 — Виправлення бренду, Telegram статусу, конструктор сценарію
- Виправлено збереження бренду: видалено неіснуючий елемент `brand-channels` з тіла PUT-запиту, через який збереження падало.
- Виправлено перевірку Telegram: `checkTelegramBot()` тепер показує реальний статус polling (`running` / `error` / `stopped`) замість фіксованого `RUNNING`.
- Замінено raw JSON textarea сценарію на дружній конструктор сцен: поля для заголовка, опису, хештегів, озвучення, список сцен з можливістю додавати/видаляти.
- Виправлено поведінку журналу оновлення: стан `<details>` тепер зберігається між оновленням snapshot.

## ПРАВИЛЬНА НАЗВА: 0.0.0.85
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.84 — Виправлення Telegram polling та publisher-worker
- Виправлено publisher-worker: health-check тепер не падає з `PermissionError`, коли каталог storage недоступний для запису.
- Додано long polling для Telegram: мігруємо з webhook на постійний опитування оновлень.

## ПРАВИЛЬНА НАЗВА: 0.0.0.84
- Виправлено publisher-worker: health-check тепер не падає з `PermissionError`, коли каталог storage недоступний для запису.
- Додано long polling для Telegram: мігруємо з webhook на постійний опитування оновлень.

## ПРАВИЛЬНА НАЗВА: 0.0.0.83
- Оновлено `VERSION` (проміжний bump без змісту коду).

## ПРАВИЛЬНА НАЗВА: 0.0.0.82
## ОРИГІНАЛЬНА НАЗВА: Merge branch 'main' of https://github.com/fylypovych/vertep
- Додано файл `releases/0.0.0.78.md` (12 рядків) у результаті злиття гілки `main` віддаленого репозиторію.

## ПРАВИЛЬНА НАЗВА: 0.0.0.81
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.80
- Оновлено `CHANGELOG.md` (8 доданих рядків) та `VERSION` (bump до 0.0.0.80) як частина підготовки релізу 0.0.0.80.

## ПРАВИЛЬНА НАЗВА: 0.0.0.80
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.78 — Виправлення Telegram polling та publisher-worker
- Додано `releases/0.0.0.78.md` (12 рядків) та оновлено `VERSION` і `CHANGELOG.md` для фіксації релізу 0.0.0.78.

## ПРАВИЛЬНА НАЗВА: 0.0.0.79
## ОРИГІНАЛЬНА НАЗВА: Migrate Telegram integration from webhook to long polling
- Додано `TelegramPollingService` з персистенцією offset, обробкою `retry`/`429` та graceful shutdown.
- Інтегровано polling у lifespan додатку з graceful shutdown.
- Додано обробник команди `/start` (для webhook і polling шляхів).
- Оновлено `telegram_status`: тепер звітує про polling-статус, bot username, last update.
- Оновлено UI налаштування Telegram: polling-контроли, перевірка бота, збереження chat ID.
- Додано тести для персистенції polling offset, обробника `/start`, збереження chat ID.

## ПРАВИЛЬНА НАЗВА: 0.0.0.78
## ОРИГІНАЛЬНА НАЗВА: Fix publisher-worker unhealthy by handling PermissionError in health check
- Виправлено publisher-worker: health-check тепер не падає з `PermissionError`, коли каталог storage недоступний для запису (publisher-worker працює як uid 10001 з read-only root та host-mounted `./storage` від root; раніше `_root().mkdir()` кидав `PermissionError` → 500 → curl failed; тепер обробляється gracefully, healthcheck проходить).

## ПРАВИЛЬНА НАЗВА: 0.0.0.77
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.77 — Виправлено падіння publisher-worker та діагностику bootstrap
- Виправлено падіння publisher-worker: додано відсутню залежність `httpx` в імедж `docker/publisher`.
- Покращено діагностику bootstrap: при таймауті перевірки здоров'я виводиться, який саме сервіс не проходить перевірку, та останні логи контейнера.

## ПРАВИЛЬНА НАЗВА: 0.0.0.76
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.76 — Виправлено налаштування Telegram та діагностику bootstrap
- Додано поле введення токена Telegram безпосередньо в картці Telegram у веб-інтерфейсі.
- Покращено діагностику bootstrap: при таймауті перевірки здоров'я виводиться, який саме сервіс не проходить перевірку, та останні логи контейнера.

## ПРАВИЛЬНА НАЗВА: 0.0.0.75
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.75 — Додано веб-налаштування Telegram без CLI
- Додано веб-налаштування Telegram: токен, `PUBLIC_URL`, webhook secret, дозволені та адмінські чати.
- `TelegramAdapter` тепер читає токен із зашифрованого сховища інтеграцій, якщо змінна оточення відсутня.
- Додано `/api/telegram/status` для перевірки поточного стану webhook та конфігурації.
- `/api/telegram/setup` тепер приймає параметри через JSON-тіло та не вимагає перезапуску CORE.

## ПРАВИЛЬНА НАЗВА: 0.0.0.74
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.74 — Додано мультиканальну публікацію та Telegram-бота з затвердженням
- Додано мультиканальну публікацію: модель каналів, CRUD API, UI керування каналами в діалозі бренду.
- Telegram-бот тепер просить вибрати бренд при створенні завдання та відправляє затвердження в адмін-чати.
- Додано стан `PENDING_APPROVAL` для завдань, які чекають затвердження в Telegram.
- Після схвалення адмін може обрати канали для публікації або опублікувати всюди.
- Додано адаптер публікації в Telegram, а також методи `send_video` і `send_photo` в `TelegramAdapter`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.73
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.73 — Виправлено зависання інсталятора при додаткових ролях
- Виправлено зависання інсталятора при додаткових ролях: додано `tee` для потокового виводу під час `service_unit_check` та `enable_service` в `bootstrap.sh`, а також `set -x` діагностику; додано відповідний тест.

## ПРАВИЛЬНА НАЗВА: 0.0.0.72
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.72 — Дозволено безпечне оновлення systemd-служб
- Дозволено безпечне оновлення systemd-служб: `vertep-update.service` тепер може перезапускати інші захищені сервіси через `update-agent.py` без помилок `unit is masked` або `permission denied`; додано регресійні тести.

## ПРАВИЛЬНА НАЗВА: 0.0.0.71
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.71 — Виправлено оновлення host-CLI у захищеній службі
- Виправлено оновлення host-CLI у захищеній службі: `scripts/vertep` тепер доступний для `update-agent` без втрати `No such file or directory`; `scripts/status.py` використовує `Path(__file__).parent` замість hard-coded шляху; додано `set -euo pipefail` для стабільності; додано тести.

## ПРАВИЛЬНА НАЗВА: 0.0.0.70
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.70 — Виправлено аварійне завершення оновлення
- Виправлено аварійне завершення оновлення при недоступних сервісах: `update-agent.py` тепер перевіряє наявність сервісів перед зупинкою, коректно обробляє 502/503 від readiness, та не падає з `SystemctlError`; додано детальне логування; `scripts/vertep` додано `set -euo pipefail`; додано регресійні тести.

## ПРАВИЛЬНА НАЗВА: 0.0.0.69
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.69 — Завершено надійне керування сервісами та оновлення
- Додано `set -euo pipefail` у `scripts/vertep` для безпечного виконання.
- Покращено `update_protocol.py` для надійного керування сервісами під час оновлення.
- Додано `releases/0.0.0.69.md` та оновлено `scripts/release.py` для нової release-ceremony.
- Додано регресійні тести для `scripts/vertep` та `core/update_protocol.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.68
- Додано `set -euo pipefail` у `scripts/vertep` для безпечного виконання.
- Покращено `update_protocol.py` для надійного керування сервісами під час оновлення.
- Додано `releases/0.0.0.69.md` та оновлено `scripts/release.py` для нової release-ceremony.
- Додано регресійні тести для `scripts/vertep` та `core/update_protocol.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.67
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.67 — Покращено керування сервісами та надійність оновлень
- Додано `set -euo pipefail` у `scripts/vertep` для безпечного виконання.
- Покращено `update_protocol.py` для надійного керування сервісами під час оновлення.
- Додано `releases/0.0.0.69.md` та оновлено `scripts/release.py` для нової release-ceremony.
- Додано регресійні тести для `scripts/vertep` та `core/update_protocol.py`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.66
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.66 — Виправлено перевірку здоров'я резервного копіювання
- Виправлено перевірку здоров'я резервного копіювання: `services/backup_service.py` тепер коректно перевіряє, чи процес backup виконується, та не повертає `HEALTHY` коли сервіс ще не готовий; додано тести.

## ПРАВИЛЬНА НАЗВА: 0.0.0.65
## ОРИГІНАЛЬНА НАЗВА: 0.0.0.65 — Виправлено формування та опис релізів
- Виправлено формування та опис релізів: об'єднано код, номер версії та український опис змін в одному основному коміті; релізний workflow більше не створює окремий коміт від бота й лише ставить тег на перевірений коміт.
- Додано обов'язкову перевірку української назви коміту, опису в `CHANGELOG.md` і нотаток релізу, а також виправлено пошкоджене кодування текстів генератора.
- Додано `releases/0.0.0.65.md` та оновлено `scripts/release.py`, `.github/workflows/release.yml`, `CHANGELOG.md` як частина підготовки релізу 0.0.0.65.

## ПРАВИЛЬНА НАЗВА: 0.0.0.64
- Додано `releases/0.0.0.65.md` та оновлено `scripts/release.py`, `.github/workflows/release.yml`, `CHANGELOG.md` як частина підготовки релізу 0.0.0.65.

## ПРАВИЛЬНА НАЗВА: 0.0.0.63
## ОРИГІНАЛЬНА НАЗВА: Improve recovery roles and admin editors
- Покращено recovery ролі: `core/first_run.py` тепер дозволяє вибирати декілька додаткових ролей при відновленні інсталяції.
- Покращено admin editors: `core/app.py` додано нові API для редагування ролей вузлів та конфігурації admin.
- Оновлено `config/node_roles.json` для підтримки recovery сценаріїв.
- Додано `releases/0.0.0.63.md` (відповідно до підготовки релізу).

## ПРАВИЛЬНА НАЗВА: 0.0.0.62
- Додано `releases/0.0.0.62.md` (13 рядків) та оновлено `VERSION` і `CHANGELOG.md` для фіксації релізу 0.0.0.62.

## ПРАВИЛЬНА НАЗВА: 0.0.0.61
## ОРИГІНАЛЬНА НАЗВА: Add guided update restart progress
- Додано керований прогрес перезапуску при оновленні: `core/app.py` отримав новий endpoint `/api/system/update/restart-progress` з покроковим звітуванням; `core/update_manager.py` тепер публікує етапи restart через події; `scripts/update-agent.py` додано детальне логування етапів та таймаутів; `scripts/vertep` додано обробку `restart-progress` команди.
- Додано `releases/0.0.0.61.md` (відповідно до підготовки релізу).

## ПРАВИЛЬНА НАЗВА: 0.0.0.60
- Додано привілейоване перезавантаження сервера в адміністративній панелі та забезпечено автоматичне відтворення кожного активного сервісу ролі Core при оновленні, залишаючи PostgreSQL і Redis запущеними.
- Додано український п'ятиетапний вигляд оновлення з живим відображенням прогресу у відсотках, читабельними повідомленнями поточного кроку, обробкою тимчасового перезапуску та автоматичним оновленням сторінки після успіху.
- Збережено детальний прогрес, генерований workflow оновлення хоста, в кінцевій історії оновлень та додано покриття API, executor, контракту та браузера для операцій перезапуску.

## ПРАВИЛЬНА НАЗВА: 0.0.0.59
- Додано API `/api/system/roles` для перегляду й конфігурації додаткових ролей вузла, оновлено `deployment_plan.py` для підтримки `additional_roles`, розширено `docker-compose.yml` змінними `NODE_ADDITIONAL_ROLES`/`SUPPORTED_TASKS`/`WORKER_REQUIRE_GPU` та додано локалізацію ролей у Web UI.

## ПРАВИЛЬНА НАЗВА: 0.0.0.58
- Виправлено зупинку оновлень адміністративної панелі перед встановленням через `Connection refused`: привілейований оновлювач хоста тепер використовує drain через відкритий HTTPS-проксі пристрою на порту 8443 замість невідкритого порту Core лише для контейнерів 8080, тоді як віддалені URL Core зберігають звичайну перевірку TLS.

## ПРАВИЛЬНА НАЗВА: 0.0.0.57
- Оновлено `update-agent.py` для підтримки HTTPS-з'єднання з локальним Core через самопідписаний сертифікат, збережено TLS-перевірку для віддалених адрес і додано відповідні тести.

## ПРАВИЛЬНА НАЗВА: 0.0.0.56
- Завершено українську локалізацію майстра підключення вузлів, включаючи його заголовок, назви ролей та пояснювальну термінологію; покриття браузера тепер захищає кожну назву ролі від регресій англійською мовою.

## ПРАВИЛЬНА НАЗВА: 0.0.0.55
- Розширено українську локалізацію Web UI: додано переклади для ролей вузлів та інших елементів, а також тест на коректність українських міток у майстрі додавання Worker.

## ПРАВИЛЬНА НАЗВА: 0.0.0.54
- Замінено сирий JSON-редактор персонажів на адаптивну українську форму для налаштувань ідентичності, мови, поведінки, зовнішності, голосу, генерації та публікації; редагування тепер завантажує поточного персонажа та відкривається стабільно.
- Локалізовано навігацію інформаційної панелі, дії, статуси та термінологію життєвого циклу для операторів українською, зберігаючи технічні ідентифікатори там, де вони потрібні для конфігурації.
- Додано покриття JavaScript-контракту та браузерні тести для створення та редагування персонажів без помилок у консолі.

## ПРАВИЛЬНА НАЗВА: 0.0.0.53
- Створено локалізовану форму редагування персонажа у Web UI (`admin-uk.css`/`admin-uk.js`), додано відповідні браузерні E2E-тести та оновлено існуючі тести на нову поведінку.

## ПРАВИЛЬНА НАЗВА: 0.0.0.52
- Виправлено фатальну синтаксичну помилку вбудованого JavaScript інформаційної панелі, відновивши навігацію, оновлення здоров'я та елементи керування життєвим циклом; CI тепер парсить кожен вбудований скрипт інформаційної панелі за допомогою Node.js.
- Bootstrap встановлює драйвер PostgreSQL для executor оновлення хосту та безпечно замінює будь-який запит у черзі, коли явний запуск bootstrap бере управління, запобігаючи `No module named psycopg` та застарілому стану `PENDING`.
- `vertep status` тепер використовує кероване середовище для ролі/назви вузла, виводить встановлену версію та показує прогрес оновлення замість повідомлення `VERTEP UNKNOWN`.
- Браузерні димові тести тепер перевіряють завантаження інформаційної панелі, навігацію JavaScript без помилок та публічний контракт здоров'я.

## ПРАВИЛЬНА НАЗВА: 0.0.0.51
- Оновлено браузерний E2E-тест: замість перевірки редіректу на First Run Wizard тепер перевіряється завантаження дашборду з навігацією та відсутністю JS-помилок.

## ПРАВИЛЬНА НАЗВА: 0.0.0.50
- Bootstrap тепер перевіряє активність `vertep-update.service` перед встановленням, скасовує заблоковані запити оновлення при перевстановленні, додано Python-залежність `python3-psycopg`, а `vertep status` тепер показує стан оновлення.

## ПРАВИЛЬНА НАЗВА: 0.0.0.49
- `vertep update` та періодичний перевірник оновлень тепер автентифікуються за внутрішнім ключем хоста замість застарілих облікових даних адміністратора bootstrap, тому створення облікового запису First Run більше не викликає відповіді HTTP 401.
- Шляхи bootstrap, оновлення та rollback видаляють лише застарілі контейнери-замінники з хеш-префіксом Docker Compose перед відтворенням, дозволяючи перерваним оновленням продовжуватися без конфліктів імен контейнерів, зберігаючи томи та конфігурацію.
- Привілейований агент оновлення використовує той самий внутрішній ключ для перевірок готовності drain під час оновлення.
- `vertep status` на стороні хоста тепер також використовує внутрішню автентифікацію, а підписані контракти runtime звітують генерацію схеми бази даних 9 після міграції розширення токенів вузлів.

## ПРАВИЛЬНА НАЗВА: 0.0.0.48
- Введено `INTERNAL_API_KEY` для ідентифікації внутрішніх запитів оновлення: Core middleware пропускає його для `/api/status` та `/api/system/update/*`, `update-agent` використовує ключ замість пароля, а `vertep-update-check.service` надсилає заголовок `X-Vertep-Internal-Key`; піднято версію `database_schema` до 9.

## ПРАВИЛЬНА НАЗВА: 0.0.0.47
- Відновлені інсталяції тепер розв'язують сервіси та можливості з завантаженого каталогу ролей, використовуючи його фактичну верхньорівневу схему; повторний bootstrap після First Run більше не завершується помилкою `Cannot iterate over null`.
- Bootstrap відхиляє збережену роль, яка відсутня в підписаному каталозі, з явною діагностикою та більше не пропонує непідтримувану застарілу роль `core-worker`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.46
- Спрощено Bootstrap: видалено роль `core-worker` з меню, перевірка ролі тепер використовує `has($role)` у `node_roles.json` і перейшла на `.[$role].services[]`, а тести перевіряють нову схему каталогу.

## ПРАВИЛЬНА НАЗВА: 0.0.0.45
- Додано міграцію бази даних лише вперед для прапорця `push_token` токена реєстрації вузлів, виправлено помилку завершення First Run як на існуючих, так і на нових інсталяціях.
- Токени реєстрації Core та інтеграційні секрети тепер готуються до того, як First Run буде незворотно позначено як завершене, запобігаючи випадку, коли помилка після коміту залишає майстра в частково завершеному стані.

## ПРАВИЛЬНА НАЗВА: 0.0.0.44
- Перенесено створення `registration_token` перед фіксацією First Run, щоб токен зберігався навіть при помилці; додано міграцію `push_token` для `node_registration_tokens` та відповідні тести.

## ПРАВИЛЬНА НАЗВА: 0.0.0.43
- First Run тепер відкладає валідацію та встановлення моделі для керованого пристроєм бекенду Ollama до моменту, коли розгортання ролі запускає Ollama; ролі Core і Text очікують сервіс, а потім завантажують обрану модель.
- Майстер завершує налаштування перед відкриттям кроку Installation Manifest, заповнює маніфест перед увімкненням кнопки завантаження та більше не стверджує, що незавершений маніфест вже доступний.

## ПРАВИЛЬНА НАЗВА: 0.0.0.42
- Оновлено валідацію AI backend: для локального Ollama перевірка контактування з сервером відкладається до deployment, First Run тепер зберігає `ai_backend` у deployment-запиті, а тести перевіряють обробку managed Ollama.

## ПРАВИЛЬНА НАЗВА: 0.0.0.41
- Майстер першого запуску більше не падає після успішної відповіді API налаштування: відсутні елементи керування підключенням Core присутні, рендеринг ролей терпить відсутність необов'язкового розмітки, та ручне введення коду налаштування оновлює URL замість безкінечного перезавантаження застарілого токена.

## ПРАВИЛЬНА НАЗВА: 0.0.0.40
- Додано перевірку у тесті, що елементи форми Core URL/Certificate/Token присутні у `setup.html`, відповідно оновлено сам wizard.

## ПРАВИЛЬНА НАЗВА: 0.0.0.39
- `/setup` тепер перенаправляє на реальний Майстер першого запуску за адресою `/setup.html`, зберігаючи одноразовий параметр запиту токена, замість повернення заповнювача неналаштованого runtime.

## ПРАВИЛЬНА НАЗВА: 0.0.0.38
- Додано route `/setup` з редиректом на `/setup.html` зі збереженням токена, оновлено `AdminAuthMiddleware` для обробки цього route, а також додано тест на переадресацію.

## ПРАВИЛЬНА НАЗВА: 0.0.0.37
- Healthcheck проксі тепер явно направляється на IPv4 loopback, уникаючи випадку, коли Alpine розв'язує `localhost` як неприв'язану IPv6-адресу та повідомляє про здоровий процес nginx як `unhealthy`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.36
- Замінено `localhost` на `127.0.0.1` у healthcheck проксі, оновлено тест деплоймент-плану для перевірки нового значення.

## ПРАВИЛЬНА НАЗВА: 0.0.0.35
- Compose тепер передає налаштований `WEB_DOMAIN` у контейнер проксі, дозволяючи автономній точці входу рендерити дійсне `server_name` nginx.
- Bootstrap повідомляє стан контейнера кожні 30 секунд під час очікування здоров'я runtime замість виглядання бездіяльним до тайм-ауту.

## ПРАВИЛЬНА НАЗВА: 0.0.0.34
- Винесено логіку запуску проксі в окремий `docker/proxy/entrypoint.sh`, оновлено `Dockerfile` і `docker-compose.yml`, додано перевірки у тести, а `qualify-release.py` тепер включає новий скрипт в артефакт.

## ПРАВИЛЬНА НАЗВА: 0.0.0.33
- Логіка запуску проксі перенесена з чутливого до лапок вбудованого Compose-команду в автономну точку входу образу; свіжі та відновлені інсталяції більше не потрапляють у цикл перезапуску з `unexpected end of file`.
- Образ проксі тепер рендерить налаштований `WEB_DOMAIN` з його шаблону перед запуском nginx та продовжує перезавантажувати nginx при зміні TLS-сертифіката або CRL вузлів.

## ПРАВИЛЬНА НАЗВА: 0.0.0.32
- Додано `WEB_DOMAIN` як змінну середовища для проксі, оновлено `proxy.conf.template` без запасного значення за замовчуванням, а також додано тести на нову поведінку проксі.

## ПРАВИЛЬНА НАЗВА: 0.0.0.31
- Bootstrap більше не викликає `docker compose wait` для вже завершеного one-shot контейнера `migrate`; код завершення міграції перевіряється безпосередньо через Docker inspect, тому успішний resume доходить до healthcheck і показу Setup URL.
- Startup Recovery unit отримав коректну секцію `[Install]`, тож `systemctl enable` більше не виводить попередження про static unit.

## ПРАВИЛЬНА НАЗВА: 0.0.0.30
- Видалено `docker compose wait migrate` з Bootstrap, додано `[Install]` секцію до `vertep-startup-recovery.service` для автозапуску при boot, оновлено тести.

## ПРАВИЛЬНА НАЗВА: 0.0.0.29
- Bootstrap став resumable та idempotent: повторний запуск зберігає паролі PostgreSQL/Redis, ключі, TLS/Node CA, роль, домен, довільні локальні параметри й Docker volumes, оновлюючи лише підписаний runtime та керовані release-параметри.
- Resume відмовляється генерувати нові credentials поверх наявних Docker volumes або encrypted secret store, якщо відповідний ключ втрачено, замість створення несумісного частково працездатного стану.
- Self-update підключено безпосередньо до GitHub Releases: release workflow публікує окремий підписаний update manifest, updater перевіряє підпис і SHA-256 пакета, а download allowlist обмежено репозиторієм `fylypovych/vertep`.
- Після успішного оновлення host-side executors і systemd units синхронізуються з активним підписаним release; CLI коректно визначає роль із `NODE_ROLE` і працює через локальний HTTPS proxy.

## ПРАВИЛЬНА НАЗВА: 0.0.0.28
- Додано побудову та підпис `update-manifest.json` у GitHub Actions, `bootstrap.sh` тепер ігнорує активні оновлення при встановленні, зберігає існуючі секрети при resume, підвищено безпеку bootstrap-скрипту, додано збирання runtime bundle та багато нових тестів.

## ПРАВИЛЬНА НАЗВА: 0.0.0.27
- License Manager healthcheck більше не намагається ініціалізувати зашифроване сховище у read-only каталозі під час чистої інсталяції.
- Startup Recovery вмикається для наступних завантажень системи, але більше не запускається паралельно з початковим Compose deployment.

## ПРАВИЛЬНА НАЗВА: 0.0.0.26
- Bootstrap тепер запускає `vertep-startup-recovery.service` з `enable`, а не `enable --now`, щоб уникнути гонки з початковим розгортанням; `license_service` більше не ініціалізує порожній secret store при healthcheck.

## ПРАВИЛЬНА НАЗВА: 0.0.0.25
- Виправлено перший запуск PostgreSQL: випадкові паролі тепер URL-безпечні, а Core і `migrate` використовують libpq DSN, тому символи Base64 більше не пошкоджують hostname або порт у `DATABASE_URL`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.24
- Замінено генерацію секретів з `openssl rand -base64` на `openssl rand -hex`, оновлено `DATABASE_URL` на libpq-формат з двома лапками, щоб уникнути помилок зі спецсимволами в паролях.

## ПРАВИЛЬНА НАЗВА: 0.0.0.23
- Публічне розгортання об'єднано в одному репозиторії `fylypovych/vertep`: Bootstrap отримує підписаний runtime із GitHub Releases, а digest-pinned образи — з GHCR; додано автоматичне підписування, публікацію та перевірку bundle.
- Правило послідовних назв комітів і релізів підтримує перенесення за основою 100: після `0.0.0.99` — `0.0.1.0`, після `0.0.99.99` — `0.1.0.0`.
- Тести ізольовано у тимчасових каталогах і синхронізовано з фоновими задачами, щоб Linux CI не звертався до `/data` та не успадковував незавершені задачі сусідніх тестів.
- Публікація основного інсталяційного релізу більше не блокується надвеликим експериментальним AMD/ROCm образом, який перевищує ліміт GitHub-hosted runner; підтримувані образи публікуються атомарно перед створенням Release.
- Вилучено зайву зміну видимості GHCR через несумісний API: образи, опубліковані з публічного репозиторію, перевіряються анонімним registry-запитом і не блокують створення GitHub Release.
- Додано PostgreSQL-backed координацію rolling update для всього кластера: глобальний fencing через advisory lock та epoch, детермінований порядок вузлів, явне просування canary, блокування dispatch під час update/rollback, автоматичний і ручний rollback до попередньої версії та відновлення після перерваного запуску.
- Міграції підтримують resumable backfill-модулі з durable checkpoint; backup/restore тепер охоплює конфігурацію, storage, PostgreSQL і Redis, перевіряє SHA-256 та безпечно відновлює AES-256-GCM snapshot без path traversal.
- Fleet readiness тепер формується з persisted Jobs і Workers та вимагає завершення drain усіма зареєстрованими вузлами; Worker обробляє окремі update і rollback requests та не приймає нові задачі під час зміни версії.
- Production Bootstrap встановлює й перевіряє NVIDIA Container Toolkit або AMD ROCm, використовує окремі signed Compose overlays для NVIDIA/AMD та зберігає правильний GPU runtime під час deployment, update, rollback, watchdog і startup recovery.
- License Manager, Dispatcher, Scheduler і Certificate Manager винесено в окремі health-checked runtime-сервіси; Core використовує окремі Dispatcher/Scheduler boundaries, а License Manager читає write-only license key із зашифрованого secret store.
- First Run перевіряє AI endpoint, HTTPS-вимоги, credentials і наявність вибраної моделі; локальну Ollama-модель за потреби можна встановити автоматично без shell-доступу.
- Installation Manifest доповнено фактичними Docker image ID/digest, станом контейнерів і health установлених модулів; deployment завершується лише після переходу всіх вибраних сервісів у healthy state.
- У Web UI додано Zero-Shell lifecycle для створення та відновлення backup, встановлення й видалення Ollama models, перегляду та оновлення TLS certificate, а також API для отримання актуального Installation Manifest.
- Runtime-конфігурацію Proxy, Prometheus, Loki, Promtail і Grafana вбудовано в незмінні образи; mutable bind-mounted configuration overlays вилучено з production Compose.
- Виправлено пошкоджене злиття, яке дублювало перевірки безпеки, логіку оновлення, кроки bootstrap, конфігурацію розгортання, секції Web UI та тести; репозиторій знову компілюється, а посилений захист гілки збережено.
- Узгоджено `VERSION`, записи журналу змін і примітки до релізів з опублікованими комітами `0.0.0.3` та `0.0.0.5`.
- Нумерація релізів тепер враховує метадані релізів без тегів, тому наступний номер залишається монотонним; для локальної розробки й тестів додано сумісну з Windows оренду блокування оновлення.
- Стабілізовано тестовий baseline: ізольовано стан API та черги між тестами, актуалізовано heartbeat-контракт Worker, виправлено фонову гонку й додано коректну поведінку Linux-only перевірок у Windows.
- Додано підписаний контракт runtime-релізу версії 2, який зв'язує каталог ролей, файловий inventory, CycloneDX SBOM, сумісність API/бази даних і незмінні digest контейнерних образів; Bootstrap тепер передає Compose лише перевірені образи.
- Update Agent тепер записує глобальний стан у переданий йому каталог операції, не покладаючись на неявний системний шлях; це усуває розбіжність між журналом агента та станом Core у тестах і нестандартних інсталяціях.
- Linux CI тепер перевіряє appliance Compose з тим самим розташуванням `.env`, яке використовує встановлений runtime.
- Додано окремі TTS, Publisher і Backup runtime-сервіси та непривілейовані контейнерні образи: TTS повертає справжній WAV через `espeak-ng`, Publisher забезпечує ідемпотентні receipts без удаваного live-успіху, а Backup створює AES-256-GCM-зашифровані snapshot із SHA-256.
- Monitoring Node отримав Prometheus rules, Loki, Promtail, захищену Grafana з автоматично налаштованими джерелами даних і початковим dashboard журналів та стану runtime.
- Bootstrap став незалежним від майбутньої ролі вузла: він запускає лише тимчасовий контур налаштування, Web Wizard формує перевірюваний запит, а привілейований host-executor застосовує виключно сервіси з підписаного каталогу ролей і прибирає тимчасовий Core для non-Core вузлів.

## ПРАВИЛЬНА НАЗВА: 0.0.0.22
- Видалено зайві 8 рядків з `.github/workflows/release.yml` (очищення workflow).

## ПРАВИЛЬНА НАЗВА: 0.0.0.21
- Незначні правки `.github/workflows/release.yml`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.20
- Оновлено `VERSION` з `0.0.0.1` на `0.0.0.20` (проміжний bump без зміни коду).

## ПРАВИЛЬНА НАЗВА: 0.0.0.19
- Розширено `tests/conftest.py` додатковими фікстурами/утилітами для тестування.

## ПРАВИЛЬНА НАЗВА: 0.0.0.18
- Розбито GitHub Actions release workflow на окремі jobs `prepare`/`build-images`/`publish-release`, додано паралельну збірку образів для 14 сервісів з архітектурними платформами.
- Додано `scripts/assemble-image-lock.py` для immutable image metadata.
- Оновлено `bootstrap.sh` для роботи з новим сервером оновлень.
- Оновлено `installer/update-public.pem` для нової release-ceremony.

## ПРАВИЛЬНА НАЗВА: 0.0.0.17
- Створено Dockerfile для кожного сервісу: `docker/comfyui-amd/Dockerfile`, `docker/comfyui-nvidia/Dockerfile`, `docker/ollama/Dockerfile`, `docker/postgres/Dockerfile`, `docker/redis/Dockerfile` (через існуючі docker/).
- Додано `scripts/build-runtime-bundle.py` для збирання підписаного runtime bundle.
- Додано `services/update_agent_service.py`.
- Оновлено `deploy/docker-compose.yml` з командою для worker та healthcheck для update-agent.

## ПРАВИЛЬНА НАЗВА: 0.0.0.16
- Незначні правки `.github/workflows/release.yml` (6 рядків).

## ПРАВИЛЬНА НАЗВА: 0.0.0.15
- Додано `scripts/release-bundle.py` для створення runtime bundle.
- Оновлено GitHub Actions для автоматичної збірки образів, пушу в GHCR та створення GitHub Release з артефактами.
- Змінено `DOWNLOAD_ORIGIN` на GitHub Releases API.
- Суттєво оновлено `bootstrap.sh` для підтримки нових release-процесів.

## ПРАВИЛЬНА НАЗВА: 0.0.0.14
- Оновлено `README.md`: перейменовано розділ «Ubuntu installation» на «Legacy/source installation», додано опис production installation через bootstrap з посиланням на download.vertep.ai.

## ПРАВИЛЬНА НАЗВА: 0.0.0.13
- Оновлено посилання на bootstrap у `README.md` та `web/index.html` з `download.vertep.ai` на `raw.githubusercontent.com`.

## ПРАВИЛЬНА НАЗВА: 0.0.0.12
- Значно перероблено `bootstrap.sh`: додано перевірки, генерацію секретів, підтримку ролей, завантаження runtime, перевірку підпису, міграції БД, systemd-юніти та завершення First Run Wizard (78+ / 59-).

## ПРАВИЛЬНА НАЗВА: 0.0.0.11
- Зроблено виконуваними інсталяційні скрипти: `installer/detect-gpu.sh`, `installer/install-comfyui.sh`, `installer/preflight.sh`, `installer/roles/backup.sh`, `installer/roles/monitoring.sh`, `installer/roles/publisher.sh`, `installer/roles/text.sh`, `installer/roles/voice.sh` (chmod 755).

## ПРАВИЛЬНА НАЗВА: 0.0.0.10
- Зроблено виконуваним CLI-скрипт `scripts/vertep` (chmod 755).

## ПРАВИЛЬНА НАЗВА: 0.0.0.9
- Зроблено виконуваним скрипт `install.sh` (chmod 755).

## ПРАВИЛЬНА НАЗВА: 0.0.0.8
- Розширено API: додано ендпоінти для керування текстовими моделями Ollama (`/api/models/text/*`) та голосовими моделями (`/api/models/voices`).
- Об'єднано інформацію про worker з реєстром вузлів.
- Додано дію `rotate` для ротації сертифікатів.
- Оновлено publisher service до v2 з розширеними можливостями публікації.
- Оновлено `worker/role_executor.py` для підтримки нових типів задач.

## ПРАВИЛЬНА НАЗВА: 0.0.0.7
- Додано скоординовані поступові оновлення з лизами обслуговування, відкачуванням навантаження, тривалими фазами, перевірками здоров'я та автоматичним rollback.
- Додано threshold-signed root metadata, авторизацію release-key, захист від повторного відтворення та примусове відкликання сертифікатів вузлів на проксі.
- Додано незмінне підготовлення релізу, атомарну активацію, rollback та інструменти збереження.
- Додано зашифровані інтеграційні секрети тільки для запису та посилений авторизацію оновлення секретів та ізоляцію ролей.
- Додано виконання ролей воркера з обмеженням можливостей та розширено enrollment вузлів, ротацію сертифікатів та поведінку самотестування.
- Додано репродуковані ворота кваліфікації пристрою та генерацію CI-доказів.
- Посилено перевірку хоста bootstrap, залежності runtime, ізоляцію служби оновлювача та відновлення після перерваних оновлень.
- Масштабно оновлено `bootstrap.sh`, `core/app.py`, `core/first_run.py`, `core/health_checks.py` та конфігурацію `config/node_roles.json` для підтримки нових ролей і обов'язкових capabilities.

## ПРАВИЛЬНА НАЗВА: 0.0.0.6
- Додано підтримку rolling update з canary deployment: нові endpoint `/api/system/update/rolling/cancel` та `/api/system/update/rolling/rollback`, поле `canary` у моделі запиту, автоматичний rollback при помилці canary.
- Додано окремий сервіс `backup-service` у `deploy/docker-compose.yml` та його реалізацію в `services/backup_service.py`.
- Оновлено `core/rolling_update.py` для координації canary з advisory lock PostgreSQL.

## ПРАВИЛЬНА НАЗВА: 0.0.0.5
- Незначні правки `tests/test_browser_e2e.py` (2 рядки).

## ПРАВИЛЬНА НАЗВА: 0.0.0.4
- Створено GitHub Actions workflow для Browser E2E-тестів з Playwright.
- Додано документацію церемонії випуску реліз-ключа `docs/RELEASE_KEY_CEREMONY.md`.
- Додано скрипт `scripts/generate-root-metadata.py` для генерації кореневих метаданих.
- Додано скрипт `scripts/production-acceptance.sh` для production-перевірок.
- Додано початковий `tests/test_browser_e2e.py` з базовим покриттям.

## ПРАВИЛЬНА НАЗВА: 0.0.0.3
- Додано потоковий сценарій bootstrap та Майстер першого запуску з семи кроків.
- Додано підписані оновлення з перевіркою контрольної суми, періодичні перевірки релізів, резервні копії, перевірки здоров'я та підтримку rollback.
- Додано реєстр вузлів, одноразові токени enrollment воркерів, облікові дані, прив'язані до вузла, атестацію сертифікатів та диспетчеризацію на основі можливостей.
- Додано розширювані ролі вузлів та планування розгортання з `config/node_roles.json`.
- Додано продуктивний проксі та топологію Compose з постійними сервісами та завершенням TLS.
- Додано міграції бази даних для реєстру вузлів та життєвого циклу сертифікатів.
- Додано самотестування обладнання воркера та автоматичну ротацію термінових сертифікатів вузлів.
- Додано документацію з безпеки розгортання та вимог інтеграції з покриттям.

## ПРАВИЛЬНА НАЗВА: 0.0.0.2
- Додано підтримку `push_token` у створенні токена реєстрації: новий параметр `push_token` у `create_registration_token`, оновлено SQL-запит вставки та JSON-серіалізацію відповіді для PostgreSQL і файлового сховища.

## ПРАВИЛЬНА НАЗВА: 0.0.0.1
- Додано стан DAG сцени/сцен, історію спроб та диспетчеризацію fan-out/fan-in для кожної сцени.
- Додано повторні спроби для кожної сцени, чергу dead-letter, відкладені Job розклади та відновлення завдань воркера.
- Додано маніфести артефактів SHA-256, provenance, перевірки цілісності та перевірені завантаження.
- Додано завантаження без залежностей та портативний імпорт/експорт ZIP-проєктів.
- Додано TTS для кожної сцени, точний тайминг сцен та конкатенацію нарації.
- Додано нормалізоване збереження PostgreSQL для сцен, артефактів та stage-attempt.
- Додано керування таймлайном, завантаженнями, експортом і dead-letter в Web UI та прогрес сцени в Telegram.
- Додано перевірки оптимістичних версій Job та розширене інтеграційне покриття.
- Додано відновлення сцен без падіння, повторні спроби сценарію/TTS/publisher та перевірені метадані платформи.
- Додано диспетчеризацію з обізнаністю про можливості та видалено head-of-line blocking відкладених завдань.
- Відтворено Web UI як чистий UTF-8 український розмітку з виглядами черги, планувальника та оркестрації.
- Додано автономний стек WORKER Compose, який не може запускати CORE, PostgreSQL або Redis.
- Зроблено оновлення, rollback і статус з обізнаністю про ролі, включаючи токен статусу вузла та обробку offline CORE.
- Додано пакети інсталятора, керовані маніфестом, та розширено попередні перевірки лише для читання.
- Ізольовано ComfyUI хоста на loopback та додано захист SSH-ключа без блокування та політику UFW за замовчуванням deny.
- Змінено оновлення CORE на очікування PostgreSQL і застосування міграцій перед перебудовою додатку.
- Прив'язано кожен результат завдання до воркера, якому належить lease, та скасовано сістерські завдання після фатальної помилки сцени.
- Додано перевірку бінарного підпису, атомарне отримання артефактів та серіалізовану обробку результатів за Job.
- Зроблено так, щоб воркери перетворювали відхилені згенеровані артефакти в нормальні невдалі результати для обробки retry/DLQ.
- Зареєстровано вкладення Telegram в маніфест артефактів та примусово перевірені завантаження на застарілих маршрутах файлів.
- Додано першокласні розподілені відео артефакти та конкатенацію FFmpeg кліпів сцен.
- Додано явний ERROR heartbeat воркера, коли потрібний GPU недоступний.
- Додано Web-елементи керування для видалення, повторної публікації, брендів та workflow.
- Зроблено ролі/профіль композиції інсталятора розширюваними через маніфест та необов'язкові хуки ролей.
- Додано GitHub Actions перевірки для Python, тестів, синтаксису shell та конфігурацій Compose.
- Додано профіль воркера GTX 1660 6 GB/Turing з закріпленими колесами PyTorch CUDA 12.4, режимом ComfyUI low-VRAM, перевіркою CUDA та метаданими heartbeat.
- Додано перевірки оновлень GitHub тільки для адміністраторів та встановлення з Web UI через постійний systemd агент хоста без відкриття Docker сокета.
