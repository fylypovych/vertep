# Встановлення

> Статус: чинний | Аудиторія: оператор | Канон: [AGENTS.md](../AGENTS.md) §12, §15.

## Вимоги

Ubuntu Server 24.04 або 26.04 (amd64/arm64), з активним systemd; обмеження драйверів і пакетів — [runtime readiness](runtime-readiness.md). Базові вимоги: RAM ≥ 4 ГБ, disk ≥ 20 ГБ, Docker + Compose, NTP, порт 8443. GPU: NVIDIA/AMD/відсутня (визначається автоматично; NVIDIA — driver + Container Toolkit, AMD — ROCm/HIP).

## Production-встановлення (одна команда)

```bash
curl -fsSL https://raw.githubusercontent.com/fylypovych/vertep/main/bootstrap.sh | sudo bash
```

Перший етап bootstrap — вибір продукту (лише під час першої інсталяції): «1) Vertep» або «2) Лабораторія Vertep (LAB, окрема VM)»; питання ставиться в терміналі навіть за `curl … | sudo bash`, без термінала (CI, автоматизація) встановлюється Vertep, явний вибір — `VERTEP_INSTALL_TARGET=vertep|lab`. Якщо на сервері вже встановлено Vertep (`/opt/vertep`), bootstrap без питань оновлює Vertep; якщо LAB (`/opt/vertep-lab`) — оновлює LAB через `bootstrap-lab.sh` тієї самої релізної версії. Vertep і LAB на одному сервері не поєднуються.

Далі для Vertep: preflight-перевірки → директорії `/opt/vertep/{data,config,logs,backups,storage,models,runtime,tls}` → завантаження runtime з GitHub Release (перевірка підпису manifest і SHA-256) → генерація секретів (`openssl rand -hex`, `/opt/vertep/config/`, `0600`) → запуск базових служб без ролі → `docker compose up` → очікування HEALTHY → міграція БД → health check відповідного підписаного runtime. CORE management/control readiness та готовність вибраних ролей мають різний scope; endpoint HTTP 200 сам по собі не доводить готовності всіх ролей. Фінал: адреса UI (`https://<адреса>:8443/` або `…/setup?token=…` для First Run Wizard) і Installation Manifest. Адресу визначає налаштований `PUBLIC_URL` у `/opt/vertep/.env`, далі явно заданий `WEB_DOMAIN` (`VERTEP_WEB_DOMAIN`); без них bootstrap показує всі глобальні адреси хоста (без Docker-мостів), а не лише першу — на multi-NIC сервері задайте `PUBLIC_URL`, щоб показувалась одна (#507). Повторний запуск безпечний: перевикористовує volumes/секрети, замінює лише release-керовані файли.

## Розгортання вузлів

Склад системних служб і модулів визначає підписаний runtime manifest (`config/deployment-services.json`). Адміністратор встановлює модулі, погоджує їхні права, задає node placement у Web UI → «Модулі» та керує дозволеними capabilities вузлів у «Вузли». Панель показує стан готовності окремо від вибраного placement. Запит розгортання і застосований план підписаної інсталяції передають системні компоненти й вибрані модулі. CLI, Update Agent, startup recovery і watchdog визначають тип вузла за застосованим планом у `config/deployment-plan.json`.

Під час першого запуску майстер показує права вибраних модулів. Після успішного розгортання служб Vertep встановлює ці модулі на локальному вузлі CORE та активує їх після звіту Worker про готовність. Перебіг і помилки видно в «Модулі».

Персонаж за замовчуванням (варіант «За замовчуванням» у Web, API без `character_id`, Telegram) задається `DEFAULT_CHARACTER` — id наявного каталогу `characters/<id>/`: для автоматизованого встановлення передайте `DEFAULT_CHARACTER` у bootstrap або впишіть його в `.env`; значення, задане в `.env`, зберігається при оновленнях. Без нього job потребує явного вибору персонажа (див. `characters-and-workflows.md`).

Модуль image запускає ComfyUI і потребує NVIDIA або AMD GPU. Якщо bootstrap при повторному запуску не виявить GPU, він прибере image зі списку активних модулів. Налаштувати модуль можна на хості з GPU.

## First Run Wizard

На чистій інсталяції Wizard пропонує встановити CORE або приєднати універсальний вузол. На CORE можна вибрати модулі й налаштувати AI Backend та Telegram. Системний Worker входить до плану CORE навіть без вибраних модулів. Для приєднання потрібні дані CORE, перевірка Docker і завершення реєстрації. Після старту Worker підтверджує готовність через heartbeat.

## Підключення Worker

У панелі CORE відкрийте **Вузли → Додати вузол**, виберіть «Універсальний вузол» і згенеруйте одноразовий токен. У First Run Wizard на новому сервері виберіть «Приєднати вузол» і введіть базову HTTPS-адресу CORE, його сертифікат і токен. Токен діє 15 хвилин. Після реєстрації хост запускає системні служби Worker із підписаного переліку. Стан Worker видно в панелі CORE. Реєстрація сама по собі не надає дозволу виконувати задачі.

## Інші режими

Деінсталяція нових runtime з ownership inventory — [vertep remove](removal.md). Видаляються також БД і дані інсталяції (з пропозицією копії перед цим); спільні залежності зберігаються; історичні інсталяції без доказів належності автоматично не видаляються.

- **Demo** (розробка): `cp .env.example .env`, унікальні паролі, `docker compose up --build`, `http://localhost:8080`. Детерміноване зображення замість GPU-моделі; результат — справжній MP4. `LOCAL_WORKER_FALLBACK=true` — лише локальний dev.
- Оновлення, backup, моделі, сертифікати після встановлення — виключно через Web UI (Zero Shell).
