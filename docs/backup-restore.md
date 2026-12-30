# Backup / Restore

> Статус: чинний | Аудиторія: оператор | Канон: [AGENTS.md](../AGENTS.md) §12, §15.

## Що зберігається

Повний склад: PostgreSQL (обов'язковий dump — пропуск dump не може завершитися успіхом), Redis, конфігурація й encrypted secrets (`/opt/vertep/config`), спільні файлові джерела `/vertep_share/library`, `knowledge`, `ai/workflows`, `system/storage`, `system/sprites` (#651). Metadata модулів є у PostgreSQL dump. Не копіюються `system/backups`, `system/logs`, `tmp_work`, `ai/models` та `inbox`. Inventory архіву підтверджує фактичний склад включно з БД. Порожні каталоги відновлюються як порожні. Архів ще включає legacy `assets` для сумісності зі старими імпортованими даними; нові файли Characters належать `library` та `knowledge`.

Архів, який створюється перед видаленням модуля (незашифрований, лише для адміністратора), — окремий механізм і system backup не замінює ([Module Contract §16](architecture/contracts/module_contract.md)).

Копія «лише БД» (`scope: db` у receipt, #524) містить PostgreSQL і Redis без файлових джерел; її відновлення повертає БД і не змінює `config`/`storage`. Receipt без `scope` — повна копія. `backup.key` і ownership inventory видалення (`removal-ownership.json`) у копію не входять і відновленням не замінюються.

Спостереження поточного хоста `config/host-health/` (#676) не входить до snapshot. При відновленні старих snapshot цей каталог не замінюється та не очищується: актуальний host probe оновлює системний таймер незалежно.

## Операції

- Створення, список (ID, час, тип, розмір, checksum/integrity), прогрес — через Web UI (**System → Zero-Shell lifecycle**) або Telegram-меню `Система` (див. `telegram.md`).
- Restore: вибір snapshot → підтвердження → maintenance/recovery state → відновлення точного складу → **обов'язкова post-restore health verification**. Без успішного health система в `NORMAL` не повертається.
- Підтвердження #677: обидва POST до `/restore/confirm` приймають лише JSON `{"token": "…"}`. Web UI/Telegram передають токен CORE у тілі, а CORE — Backup Service у тілі; токен у URL не підтримується. Старий клієнт отримає відмову; штатний proxy відкидає query, не записуючи URL, а прямі Uvicorn access logs обох сервісів зберігають лише шлях і статус. Сторонній proxy, який уже отримав URL від застарілого клієнта, може мати власні журнали. Токен одноразовий, прив’язаний до snapshot, дійсний 300 с; не включати його до журналів, аудиту чи діагностики.
- Якщо після restore бракує свіжого host observation (відсутній/прострочений) або актуальної готовності Worker, Backup Service лишає систему в RECOVERING і повторює перевірку до `BACKUP_POST_RESTORE_HEALTH_TIMEOUT` (типово 45 с). Свіжий негативний host probe, інша реальна несправність чи вичерпання таймауту блокують NORMAL з конкретною причиною.
- Restore поверх активних записів у `NORMAL`/`UPDATING` заборонено; стан контролюється протягом усієї операції.
- Помилка — контрольований перехід у безпечний системний стан з реальною зміною стану (не імітацією виклику).
- Remote copy: результат перевіряється, помилки політики сховища показуються; receipt чесний.

## Перевірка відновлення

Production `backup-service` отримує `BACKUP_ROOT=/data/backups` через
`deploy/docker-compose.yml`, який входить у runtime bundle для інсталяції та
оновлення. Bind mount `/vertep_share/system/backups:/data/backups` зберігає snapshot і receipt
у `/vertep_share/system/backups`. Root filesystem залишається
`read_only: true`; `/health` перевіряє фактичний запис тимчасового файла та повертає
HTTP 503, якщо каталог неможливо створити або використати для запису.
Ключ читається з `/run/secrets/backup_encryption_key`.

До перемикання на нові mounts штатне оновлення має перевірити перенесення
legacy snapshot і receipt в `/vertep_share/system/backups` зі збереженням
старих даних протягом відкатного періоду, застосувати новий Compose та
перестворити контейнер. Сам факт існування каталогу не підтверджує перенесення.
Самого restart зі старою конфігурацією недостатньо. У старих snapshot з
окремими мітками `storage` і `system-storage` обидва дерева відновлюються
в канонічний `system/storage`; суперечливі файли за однаковим шляхом
блокують відновлення до зміни БД та робочих файлів.

Аудит writable paths: snapshot і тимчасові файли restore використовують
`BACKUP_ROOT`; відновлення джерел пише в змонтовані `/data/config`, `/data/storage`
(хост `system/storage`), `/vertep_share/library`, `/vertep_share/knowledge`,
`/vertep_share/ai/workflows`, `/vertep_share/system/sprites` і legacy `/vertep_share/assets`.
Backup Service має writable tmpfs `/tmp` (512 MiB) для обмежених тимчасових
операцій. PostgreSQL dump та матеріали відновлення БД пишуться на файловий
розділ резервних копій (`BACKUP_ROOT`), а не в tmpfs; для них потрібен вільний
простір на цьому розділі.

У production Compose `BACKUP_REDIS_LOGICAL=true` вмикає логічний експорт та
імпорт ключів через підключення до запущеного Redis, сумісно з AOF; порожній
`BACKUP_REDIS_DUMP_CMD` не запускає зовнішній RDB dump. Backup
Service не монтує Redis data volume й не копіює `dump.rdb` поверх AOF.
Це опис саме Backup Service: окремий host update/rollback executor може
працювати зі своїм історичним snapshot-контрактом.
Довільні `BACKUP_*_CMD` і `BACKUP_SOURCES` мають використовувати доступні
mounts.

Штатний сценарій приймання: backup → контрольована зміна/видалення даних → restore → verified health (файли, записи БД, jobs/history/receipts, checksums). Успішний mock restore доказом не є.

## Копія перед видаленням (`vertep remove`)

`vertep remove` пропонує копію `full`/`db`/`none` ([removal](removal.md#резервна-копія-перед-видаленням)) і зберігає її з ключем шифрування в `/var/backups/vertep/<snapshot_id>/` поза інсталяцією. Відновлення після повторної інсталяції на тому самому сервері:

1. Перед bootstrap: `install -d -m 0700 <root>/config && install -m 0600 /var/backups/vertep/<snapshot_id>/backup.key <root>/config/backup.key` — нова інсталяція використовує той самий ключ, решта стану лишається чистою (майстер першого запуску).
2. Після майстра: скопіювати `<snapshot_id>.vtbackup*` і `<snapshot_id>.json` у `/vertep_share/system/backups/`.
3. Адмін-панель → snapshot → відновлення з підтвердженням; post-restore health обов'язкова.

CLI видалення зчитує нову копію з перевіреного mount Backup Service (legacy
`<root>/backups` або `/vertep_share/system/backups`) і переносить її за межі
інсталяції лише після повторної перевірки. Наявні копії на спільному диску
не вважаються власністю installation root тільки через bind mount: вони та
їх ключ лишаються поза автоматичним видаленням, про що повідомляється у плані.

Без старого ключа копію розшифрувати неможливо. Копія «лише БД» не повертає файли сховища: зашифровані секрети БД, що залежать від файлів `config` старої інсталяції, після такого відновлення можуть бути недоступні.

## Команди бази даних і віддаленого копіювання

- Вбудовані `pg_dump`, `pg_restore` і `redis-cli BGSAVE` запускаються списком аргументів, без shell. Параметри підключення беруться з `POSTGRES_HOST`/`POSTGRES_PORT`/`POSTGRES_USER`/`POSTGRES_DB` і `REDIS_URL`. Паролі передаються лише через env процесу (`PGPASSWORD`, `REDISCLI_AUTH`), тож у списку процесів їх не видно.
- Для `rediss://` зберігається TLS (`--tls`); ACL username із `REDIS_URL` передається через `--user` після URL decoding. Пароль залишається в `REDISCLI_AUTH`, а не в аргументах команди.
- `BACKUP_PG_DUMP_CMD`, `BACKUP_PG_RESTORE_CMD`, `BACKUP_REDIS_DUMP_CMD` і `BACKUP_REMOTE_CMD` — override оператора. Це shell-рядок під відповідальність оператора: pipe і змінні працюють як раніше. Порожнє значення вимикає відповідний dump.
- У `BACKUP_REMOTE_CMD` шлях snapshot підставляється замість `{file}`/`{path}` уже екранованим (`shlex.quote`), тому власні лапки навколо плейсхолдера не потрібні.
- Помилка будь-якої команди — жорстка помилка snapshot чи відновлення.

## Зв'язки

- Pre-update backup — частина `update-system.md`.
- Користувацькі `characters/brands/workflows` переносяться зі старого ephemeral root до його заміни; видалені користувачем записи seed не повертає.

### Контракт відновлення спільного сховища #651

Нові references і Knowledge записуються через CORE Gateway, а БД модуля містить лише metadata.
Перевірка повної копії охоплює видалення reference, джерела Knowledge та його чанків,
відновлення файлових джерел і реального PostgreSQL, повторне отримання контрольних SHA-256,
створення нового завдання генерації з відновленим reference. GPU-рендер та стендове приймання
виконуються окремо за відповідним `ir`.
