# #612: аудит інкрементальної доставки

Базовий commit: `11308e1d3dfb5c29749af8752573f095f5a41a74` (0.0.5.61).
Огляд коду й автоматизований протокол, не результат фізичного OCI прогону.
[Попередня звірка](https://github.com/fylypovych/vertep/issues/612#issuecomment-7736864095).

| Область | Що видно з коду | Що ще треба довести |
|---|---|---|
| Контексти | `docker/web-ui/Dockerfile`: root context, залежності з web-v2 lockfile, збірка Angular, фінальний nginx; identity впікається після збірки. CORE `Dockerfile` копіює core/worker/services/modules, але не web-v2. Publisher App копіює core/logging_config.py і publishers, має власний pinned httpx, не root requirements. | Web UI зміна не перебудовує незалежних споживачів; зміна справді спільного файлу охоплює залежних. |
| Бази та pins | CORE/Python і Node/nginx у production Dockerfiles задані тегами. Протокол фіксує ці input digests окремо від тестової заміни бази. `docker/comfyui-{nvidia,amd}/Dockerfile` фіксують git commits custom nodes, що не дорівнює digest базового image. | Стабільність rebuild і base invalidation за порівнюваних входів; повне фіксування apt/npm/pip inputs поза цим протоколом не доведене. |
| Production compose | `deploy/docker-compose.yml` визначає окремі Web UI, CORE, Worker і Publisher Worker image refs; Dispatcher, Scheduler та деякі інші сервіси використовують CORE fallback. Root `docker-compose.yml` має локальний build і не замінює production compose. | Пов'язати реальний image lock із runtime container IDs до/після та підтвердити вибірковий pull/recreate. |
| Release / міжrunner cache | `.github/workflows/release.yml` задає cache-from/to, `.github/workflows/component-release.yml` публікує підписані компоненти; правила impact і image grouping у `scripts/component-release.py`, `config/components.json`. | Два справжні CI runners і GHCR cache. Локальні два чисті builder-контейнери протоколу перевіряють механізм імпорту, але не інфраструктуру GHCR. |
| Bootstrap / update | `bootstrap.sh`, `scripts/assemble-image-lock.py`, `scripts/update-agent.py`: перевіряти підписані артефакти, image refs, health, rollback. `UPDATE_RELEASE_RETENTION` за замовчуванням 3 у update-agent; prune окремий крок. | Звірити on-target deployed SHA/digests, перевірки підписів, health і попередній release після rollback; перевірити retention трьох версій незалежно від видалення образів. |

## Виконуваний протокол

- `bash -n scripts/test-oci-incremental.sh` і `scripts/test-oci-incremental.sh --plan`: PASS.
- `scripts/test-oci-incremental.sh --disposable NEW_REPORT_DIRECTORY` на ізольованому Linux Docker з buildx і локальним socket. Передати чотири перевірені pins: `OCI_BENCH_PYTHON`, `OCI_BENCH_NODE`, `OCI_BENCH_NGINX_A`, `OCI_BENCH_NGINX_B`. Не використовувати daemon загального/бойового стенду: протокол залишає свої тестові image refs і використовує локальний cache.
- Вхідний код — git archive точного HEAD, а не незакомічене дерево; A/B лишає SHA та версію незмінними, крім identity-сценарію. Зміни: rendered Web title, тільки root Python dependency, спільний CORE+Publisher input, інший nginx digest. Порівнюються стиснені registry layer digests і manifest digests, не Docker diff IDs.
- У каталозі доказів: source SHA, pins, команди, input diffs, BuildKit logs, registry manifests, pull progress і registry access logs, summary JSON. Фактичні bytes — payload успішних blob GET у логах (не TLS/wire overhead). Download/extraction — observed phase event spans, не точна серверна тривалість; null за відсутності доказів. Зміна manifest є перевіркою вихідного артефакту, не підтвердженням відбору deploy/update.
- Усі baseline і candidate pulls використовують спільний daemon із накопичувальним кешем, зокрема між компонентами й сценаріями. Ці байти є спостереженням для порядку запуску, не ізольованим A/B і не cold-cache доказом. Для приймання потрібен новий Docker data-root для кожної пари «сценарій × компонент»: лише A, потім відповідний B; окремий чистий B для cold comparison. Видалення image refs не еквівалентне очищенню content store.
- **Не виконано:** на доступному хмарному середовищі немає Docker CLI/daemon; нових OCI digests, measurements, build/cache PASS або стендового приймання не заявлено. Історичні 2,90 MB не перенесено на цей SHA.

## Підтвердження інших критеріїв

Ізольована зміна Web UI й shared-contract мають окремо показати production release impact і runtime pull/recreate; фіксувати service/container IDs, підписаний bundle digest, health і retention до/після, а не повторювати інсталяційні сценарії #596/#597. Випадки невідповідності manifest і відсутніх метрик залишати FAIL/NOT PROVEN відповідно.
