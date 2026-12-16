# TASK-149 / #613 — Підсумкова матриця доказів Vertep §1–§5

**База звірки:** [main 0.0.5.70, `1489ccb0b47169d8c09c5ef9c908331790a49134`](https://github.com/fylypovych/vertep/commit/1489ccb0b47169d8c09c5ef9c908331790a49134). Це **VAR-зведення**, не зміна scope, не повтор тестів і не приймання. Статус наведено для конкретного доказу, а не для всього розділу. Закриті джерела лишаються історією, не відкритими власниками.

## Реєстр доказів

- **E70 — ПУБЛІКАЦІЯ КОДУ, НЕ CI/РЕЛІЗ:** [0.0.5.70](https://github.com/fylypovych/vertep/blob/1489ccb0b47169d8c09c5ef9c908331790a49134/releases/0.0.5.70.md), зміни панелі та регресійні тести в дереві коду. Під час звірки для цього SHA не знайдено запусків Actions за `push`, `workflow_dispatch` або `release`. Наявність тесту в гілці або release notes не є результатом CI, контейнерним digest чи фактом деплою.
- **E69 — HOSTED PASS:** [main 0.0.5.69, `2bc21943eb7f3f5dbf9d2da7eef794387fea3198`](https://github.com/fylypovych/vertep/commit/2bc21943eb7f3f5dbf9d2da7eef794387fea3198), [CI](https://github.com/fylypovych/vertep/actions/runs/49614987921), [Browser E2E](https://github.com/fylypovych/vertep/actions/runs/49614996705), [Component releases](https://github.com/fylypovych/vertep/actions/runs/49618489743), [Vertep Release](https://github.com/fylypovych/vertep/actions/runs/49629601225) успішні. Це evidence тільки для .69: ручні запуски не доводять відбір на `push`/PR, збірка образу не доводить GPU/runtime, release не доводить multi-host rollout або приймання без LAB. OCI digest для фізичного доказу підставляти тільки з верифікованого release lock і фактичного звіту стенду, не з результату job.
- **E62 — ПУБЛІКАЦІЯ КОДУ:** [release notes 0.0.5.62](https://github.com/fylypovych/vertep/blob/4b3c3214e372826a6d37d5ec0ee315354342e10b/releases/0.0.5.62.md): #599 applied plan/inventory і очищення legacy env, #611 відбір важких CI jobs, #612 ізольований OCI-протокол/аудит. Це не hosted CI, Docker/GHCR або фізичний PASS.
- **EN — ЛОКАЛЬНИЙ PASS:** [#596 · 208 перевірок](https://github.com/fylypovych/vertep/issues/596#issuecomment-7737207639), `11308e1d3dfb5c29749af8752573f095f5a41a74` (.61), Linux/Python 3.12, Chromium, тимчасовий PostgreSQL 16.16. Без Docker/systemd і живих інтеграцій; restore і rollback лише у межах локальних сценаріїв.
- **EG — ЛОКАЛЬНИЙ PASS:** [#597 · 176 перевірок](https://github.com/fylypovych/vertep/issues/597#issuecomment-7737208187), той самий .61 SHA, CPU-контракти/процесні тести й Browser E2E; підставний ComfyUI, без Docker/CUDA/ROCm. Не доказ фізичного GPU.
- **ES42 — СТЕНД PARTIAL:** [#596 .42](https://github.com/fylypovych/vertep/issues/596#issuecomment-7658607987), `301c0231e00ec6c739a83ae6ee548c1a2e54798e`; один CORE, LAB SSO і живий каталог, health/read-back, Ollama DELETE 404, dry-run; PostgreSQL/Redis digests відрізнялися від маніфесту, GPU виявлено, тому це не чистий NOGPU. [Уточнення](https://github.com/fylypovych/vertep/issues/596#issuecomment-7659108180): модульний Character read-back з brand scope, dispatch/claim, FAIL script result/retry, модульного персонажа не було в селекторі. [Скасування](https://github.com/fylypovych/vertep/issues/596#issuecomment-7659125829): API/lease та черги перевірено, фактичний процес ОС не перевірено.
- **ES28 — ІСТОРИЧНІ FAIL/BLOCKED:** [#597 .28](https://github.com/fylypovych/vertep/issues/597#issuecomment-7562709519), `b34a1c9cda9448da76d83463aaab6b18d3aee4f5`; RTX 3060 Laptop 6144 MiB, помилка VHS/libGL, CUDA false, відсутній придатний checkpoint.
- **ES46 — СТЕНД PARTIAL:** [#597 Job 2026-000006](https://github.com/fylypovych/vertep/issues/597#issuecomment-7673898230), старіший підписаний NVIDIA runtime + ручні зміни `cbe435cc`/.45 і `8078a262`/.46, **єдиний deployed SHA/digest не підтверджено**. Telegram→сценарій→5 кадрів IP-Adapter→approval→`ASSET_GENERATION`/5 задач. Доставка всіх фото не засвідчена; готове відео, Voice, монтаж, релізний D12, AMD і recovery без дублювання не доведені; окремий CUDA STT лише в тестовому образі.
- **EC — КОНТРАКТНИЙ PASS:** [#607](https://github.com/fylypovych/vertep/issues/607#issuecomment-7669096319), main .44 `c75e1a04a2bfd34f06b66d0a441def25073e5d55`, [тести додано](https://github.com/fylypovych/vertep/commit/b504bbed803eaea4a342b452d0f5ce6fd3a374f2) у .39. `7 passed, 1 warning in 1.50s`: S03 requires_confirmation=false і POST без підтвердження приймається; S04 requires_confirmation=true, без підтвердження 403. Виконання сценаріїв підмінено; **фізичний S03 лишається #597**, D12 smoke — #615. S03 smoke не заміняє фізичну генерацію та task/node trace.
- **EP2 — ІСТОРИЧНО ПІДТВЕРДЖЕНО:** [джерело §3](https://github.com/fylypovych/vertep/issues/576#issuecomment-7407713358), [підсумок #504](https://github.com/fylypovych/vertep/issues/504#issuecomment-7041326083): код/SHA/tests 13 дочірніх #492–#504. Не підміняти ці окремі SHA базою E62.

## §1–§2 · Рішення #566 / реалізація #567

| Критерій | Доказ/межа | Чинний залишок |
|---|---|---|
| 27 погоджених рішень, retirement семи deployment-ролей; legacy відокремлено | рішення власника в джерелах #576; E62 — applied plan/inventory; E69 — контрактні перевірки retirement/enrollment; актуальну парність чистого і старого env ще не підтверджено | [#599](https://github.com/fylypovych/vertep/issues/599#issuecomment-7763529782): bootstrap і `vertep apply-update`; #596/#597 — реальні регресії |
| Чиста інсталяція без міграції, основна URL, Wizard/початкові модулі й автоматичний update-check | E69 — кореневий маршрут і readiness окремо; ES42 — наявна інсталяція | [#617](https://github.com/fylypovych/vertep/issues/617#issuecomment-7763534337) ← #600: Browser Wizard з реальним API/reconciler, права, порожній вибір, lifecycle 4 модулів і update-check; #596 чистий NOGPU, застосовне GPU у #597 |
| Універсальний enrollment, capability dispatch, реальний Worker, старі credentials не заміняють readiness | ES42 показав READY й частковий dispatch; E69 — локальні DB reconnect і контракт Characters/Gateway, але не production D10 | #599, [#618](https://github.com/fylypovych/vertep/issues/618#issuecomment-7763534946) ← #602, #619 ← #609; #596/#597 |
| Text Worker Ollama, SMB за фактичними можливостями, межа секретів | ES42 — негативний DELETE 404; поріг сховища локально, ролі SMB не підтверджено на актуальній інсталяції | [#619](https://github.com/fylypovych/vertep/issues/619#issuecomment-7763535504): mount окремого Text Worker, клієнт SMB і модель доступу, update/recreate; #596/#597 за топологією |

## §3 · #569 / #487

| Критерій | Статус і доказ або відкритий власник |
|---|---|
| P1 контракти/docs/AGENTS, RBAC і LAB isolation | PARTIAL: E62 зміни коду, E69 контрактні перевірки, джерельна матриця #569; #599/#617/#618/#619, #596/#597 |
| P2 дочірня реалізація | ПІДТВЕРДЖЕНО EP2 в історичних межах. Новий E70 UI-код не закриває [#610](https://github.com/fylypovych/vertep/issues/610#issuecomment-7763530419): залишаються візуальні пари, теми, розміри, RBAC/i18n/доступність і погодження власника. |
| P3 module/node lifecycle, дані/IDs/references/secrets/approvals/receipts, відсутність дубльованих effects, відновлюваний архів | PARTIAL EN/E69/ES42/ES46; #618 для Dispatcher, Monitoring і restore/Characters; #596/#597 — збереження даних та наскрізні докази |
| P4 Vertep NOGPU без LAB | PARTIAL EN/ES42; #596 (не зараховувати GPU-enabled ES42 за чистий NOGPU) |
| P5 фізичний GPU | BLOCKED end-to-end: ES28/EG/ES46. [#615](https://github.com/fylypovych/vertep/issues/615#issuecomment-7763532823) ← #606: harness перевірений фікстурами, обидва фізичні варіанти NOT RUN. #597 — медіаконвеєр/D12/S03, не підміняти smoke |
| P6 застосовна інтеграція з LAB | PARTIAL ES42, див. §4; #596/#597. Vertep приймається окремо без обов’язкового LAB |
| P7 повнота/прозоре перенесення | OPEN #613; не вважати відсутність стенду або закриті історичні Issues доказом |
| P8 приймання власником | OPEN #613; рішення про архітектуру ≠ приймання реалізації, автоматичного/делегованого закриття немає |

## §4 · #570 / #491: LAB окремо від Vertep

| Критерій | Статус/джерело | Чинна перевірка |
|---|---|---|
| L1 окрема VM, автономний запуск; ізоляція БД/Redis/socket/volumes/secrets | ES42 LAB endpoint не доводить ізоляцію; Developer mode не заміняє VM | #596 VM, #597 реальні lease/revoke/VRAM |
| L2 дві панелі, optional підключення; L3 admin-only; L8 HTTPS без SSH-тунелю | ES42 підтвердив LAB SSO/каталог на цій топології; у E69 пройшов hosted `lab-web-e2e`, не доказ окремої VM, RBAC/PKI чи приймання Vertep без LAB | #596, #613 |
| L3а годинна синхронізація, 24 год кеш, відкликання, аудит офлайн-входу; L4 один LAB state/api | Погоджено у #570, цілісного доказу після втрати зв’язку немає | #596, #613 |
| L5 підписаний package/digests, compatibility, Developer mode і явний Ed25519 trust форку | Узгоджено у #570; не PASS за SSO чи локальним тестом | #596 чистий стенд, #597 GPU, §5 |
| L6 live catalog і owner selection; L7 audit/probes | ES42 читання каталогу; #596 не мав конкретного rt-маркера; запуск/журнал/доставка не доведені | #596, #597 S03 |
| AC1 scoped package/grant; AC2 import/hashes/STALE; AC3 dependencies/runner/verdict; AC4 restart/idempotency | PARTIAL код/EN; ES42 каталог, EC тільки контракт S03. Потрібен allowed package→реальний запуск→recovery без дублювання | #596 (#561/#491), #597 (фізичний S03), #613 зведення |
| AC5 expected/actual/identity/hashes; AC6 незалежна підписана перевірка; AC7 owner verdict/owner-only close; AC8 позитивні/негативні інтеграційні tests exact SHA | Відкрите наскрізне підтвердження; EG/EN не засвідчують усі тестові межі або production reviewer; owner acceptance окремо | #596/#597 застосовні VM/GPU докази, #613 рішення; #570 закритий як історичне джерело |

## §5 · #571 / #509: оновлення

| Критерій | Статус і чинний залишок |
|---|---|
| Версії, підписані релізи, exact-SHA CI (#510) | #510 closed/completed — історична реалізація. E69 — успішні компоненти, підписаний release flow і release-gate на .69, не .70. [#611](https://github.com/fylypovych/vertep/issues/611#issuecomment-7763531001): impact є в CI, але потрібні пари run/skipped на незалежній і спільній зміні саме push/PR; OCI delivery #612 |
| Registry/GitHub sources/trust/cache (#511) | #511 closed/completed — історична реалізація; E69 — факт hosted build/publish, не вимір доставки. [#612](https://github.com/fylypovych/vertep/issues/612#issuecomment-7763531603) — disposable A/B для незалежної зміни, identity, спільної залежності й бази; digests/bytes/extraction, міжrunner GHCR cache та rebuild/pull/recreate; #596 — trust, підпис і сумісність на стенді |
| Admin confirmation, dependency order, rollout (#512) | #512 історична реалізація; EN module-update/fencing локально, E69 — контрольовані Fleet jobs. На погоджених фізичних/VM-вузлах ще потрібні dependency order, rollout/drain, promotion/cancel й health gate підписаної збірки: #596/#597 |
| Snapshots/retry/rollback/retention трьох версій (#513) | #513 closed/completed — не фізичний PASS; EN локальні backup/restore, ES42 тільки dry-run для видалення, E69 — hosted bootstrap/persistence acceptance. #618 і #596/#597 — чиста інсталяція, signed restore і recovery; #612 для застосовної delivery-регресії |
| Автономне A/B агента (#514) | #514 історична реалізація; не підміняти A/B runtime recovery OCI-порівнянням A/B. #596 — контрольовані переривання та recovery/read-back |
| Updates UI, recommendations/journal (#515) | #515 історична реалізація; #596 реальні progress/failure/recovery й healthy після reboot, журнал і кореляція операцій. Не зараховувати UI сам по собі за rollback |

## Межі остаточного приймання

| Незалежна межа | Що лишається |
|---|---|
| Vertep без LAB (чистий CORE NOGPU) | [#596](https://github.com/fylypovych/vertep/issues/596#issuecomment-7737207639): окремо довести чисту інсталяцію без LAB, рознесені ролі/PKI, контрольований restore/rollback/remove на disposable VM і multi-host rollout. ES42 не є чистим NOGPU. |
| Vertep GPU | [#597](https://github.com/fylypovych/vertep/issues/597#issuecomment-7737208187): підписаний фізичний pipeline із trace і digest, S03, D12 і recovery без дублювання. Job 2026-000006 частковий, не доказ готового відео чи фінального SHA. Ізольований двоваріантний smoke #615 доповнює, не замінює цей прогін. |
| LAB як окрема VM та опційна інтеграція | §4, #596/#597 за рольовою топологією: ізоляція, RBAC/PKI, офлайн-вхід/відкликання, докази AC1–AC8. LAB не є умовою приймання Vertep без LAB. |
| Owner sign-off за §§1–5 | **OPEN #613:** зафіксувати рішення власника з посиланнями на точні докази; архітектурне рішення, успішний job чи оновлення матриці не є таким погодженням. |

## Локальне доопрацювання після E70, не опубліковане

Для робочого дерева на базі E70 пройшли 205 цільових Python-перевірок (1 пропущена, 1 поза вибіркою) і 17 браузерних сценаріїв зі підставними даними. Це не результат CI для E70 чи для майбутньої версії. Зокрема:
- #599 — статуси виконання використовують IDs модулів, парний тест підтверджує однаковий вибір сервісів для чистої та старої конфігурації; сумісне API лишилося, повного запуску на хості не було.
- #611 — класифікація перевірена на локальних Git-історіях для push/PR; фактичні hosted `skipped/run` ще не виміряні.
- #612 — ізольовано методику холодного/теплого pull та перевірено відбір залежних компонентів; не виконано реальні Docker/registry вимірювання або `pull/recreate`.
- #615 — перевірено попередню валідацію підпису та прив’язку до OCI digest на синтетичному релізі; обидва фізичні прогони лишаються `NOT RUN`.

### Подальші локальні докази #616–619, ще не опубліковані

- #616: проєкція дошки підтверджує активні task/Worker через свіжий heartbeat; джерело стану лишається CORE, Studio згодом споживає дані без керівних дій.
- #617: існує браузерний доказ Wizard зі штатним API/reconciler і тимчасовим PostgreSQL для готовності, помилки та порожнього вибору; системний виконавець, Redis і спостереження Worker контрольовані.
- #618: перезапуск тимчасового PostgreSQL підтвердив повторне читання даних Brands/Characters та локальну видачу scoped credentials Monitoring. Повний CPU dispatch, Loki/Prometheus та контейнерний restore не зараховані.
- #619: локально перевірено відмову pull до завантаження і узгодження шляху в production Compose. Мережеві SMB-тести й довговічність mount/секретів потребують ізольованого стенда; права адміністратора не звужено.

**Висновок:** матрицю актуалізовано до E70 без перенесення PASS із E69, EN, EG або історичних стендів. Дочірні роботи, візуальне погодження #610, необхідні стендові перевірки та рішення власника лишаються відкритими. Нових критеріїв не додано.
