# Web UI — гід

> Статус: чинний | Аудиторія: оператор | Канон: [AGENTS.md](../AGENTS.md) §13.

Активна адмінпанель — `web-v2` (Angular, українська).

## Розділи

- **Jobs** — список, фільтри, створення; картка Job: timeline подій (зі структурованим контекстом attempt/worker/task/artifact/error), previews, артефакти з verification, історія версій.
- **Queue** — черги, lease, dead-letter з ручним retry.
- **Fleet** — вузли: planned/installed/healthy, capabilities, метрики, remote controls (restart/update з видимим ефектом).
- **Dashboard** — KPI і реальні метрики; порожні стани чесні.
- **Channels** — readiness платформ, receipts публікацій.
- **System** — захищені інтеграції, моделі, провайдери, оновлення, backup, безпека, сертифікати, alerts/logs/health.

## Дії Job

Pause / Resume / Retry / Regenerate / Cancel / Delete / Approve / Publish — кожна прив'язана до дозволених станів, прав і in-flight запиту; недоступна дія пояснює причину (стан системи, роль, конфлікт версій 409).

## Review-цикли

Script → storyboard (сцени, промпти, версії) → voice/video previews → video revision/approval → publish. Усі мутації показують loading/empty/error і завершення skeleton; дати — у форматі дд.мм.рррр гг:хх; навігація — клавіатурою, діалоги — з focus/Escape.

> Деталі окремих flows (storyboard, video review) і відомі прогалини — у відкритих `i`/`ir` Issues.

### Файловий менеджер (підготовчий патч #651)

У Mission Control, **Контент → Файловий менеджер**, можна переглядати
дозволені каталоги, завантажувати та скачувати звичайні файли, перейменовувати
їх, створювати й видаляти порожні теки. Ліміт одного upload — 100 MiB
(також діє загальний ліміт API). Адміністратор може окремо переглядати
`config/` і `tls/` тільки для читання та завантаження; дії записуються в
audit без вмісту файлів. Модератор бачить лише зареєстровані теки власних брендів.

До підключення синхронізації Characters/Brands менеджер блокує прямі зміни
`references/`, `knowledge/`, `brand.json` і `system/sprites/`, щоб
не пошкодити облік, права та чанки в модулі. Порожні цільові каталоги не є
доказом, що дані вже перенесено. Це не завершення #651.
