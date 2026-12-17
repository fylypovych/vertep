# TASK-149 / #631 — Підсумкова матриця доказів Vertep §1–§5

**База звірки після E70:** [main 0.0.5.96, `145398ee5ce04074c0786995f9060a3ea618aa40`](https://github.com/fylypovych/vertep/commit/145398ee5ce04074c0786995f9060a3ea618aa40). Це зведення погоджених [§§1–5 #576](https://github.com/fylypovych/vertep/issues/576) і залишку [#631](https://github.com/fylypovych/vertep/issues/631) після #613, не зміна scope, не повтор стенду й не приймання. Статус наведено для конкретного доказу, а не для всього розділу. Закриті джерела лишаються історією, не відкритими власниками.

## Реєстр доказів

- **E96 — ПУБЛІКАЦІЯ КОДУ:** `145398ee5ce04074c0786995f9060a3ea618aa40` (.96). Виправлення синхронізації Worker на хості під час оновлення й відкату; стан гілки не є доказом нового пакета, застосування на стенді чи recovery для цього SHA.
- **E95 — HOSTED PASS І ПУБЛІКАЦІЯ:** `1350f397f6dea4c0cc7253a7101abdc50c896fdb` (.95), [CI](https://github.com/fylypovych/vertep/actions/runs/50023722724), [Browser E2E](https://github.com/fylypovych/vertep/actions/runs/50023826447), [Vertep Release / release-gate і publish](https://github.com/fylypovych/vertep/actions/runs/50034231825), [реліз](https://github.com/fylypovych/vertep/releases/tag/0.0.5.95). Окремі [Component releases](https://github.com/fylypovych/vertep/actions/runs/50049145363) опублікували [Characters 0.0.4.24](https://github.com/fylypovych/vertep/releases/tag/characters.0.0.4.24). Не переносити PASS на .96. Ручні запуски не доводять відбір push/PR; публікація не доводить чисту інсталяцію, rollback чи фізичні GPU/VM.
- **E79C — HOSTED PASS У МЕЖАХ КОНТРАКТІВ:** `1754b7c523ce2901dbfc48db6c7c17d6a31fca47`, [Browser E2E](https://github.com/fylypovych/vertep/actions/runs/50009397732) і [push CI](https://github.com/fylypovych/vertep/actions/runs/50009397804). [Звірка Wizard #617](https://github.com/fylypovych/vertep/issues/617#issuecomment-7802170567): штатний API/reconciler, PostgreSQL, права, порожній вибір і ACTIVE/READY чотирьох модулів; сигнали готовності хоста й Worker контрольовані, реальний systemd лишається #596. У push CI на цьому SHA всі чотири важкі jobs виконано; [release-gate](https://github.com/fylypovych/vertep/actions/runs/50014922434) пройшов, але окрема збірка Character Engine зірвала публікацію в цьому запуску. Пропуски на незалежному push/PR цим не засвідчені.
- **E95L — ЦІЛЬОВА ЛОКАЛЬНА ЗВІРКА:** [#613 на SHA .95](https://github.com/fylypovych/vertep/issues/613#issuecomment-7802175546), 205 перевірок; автоматизоване покриття deployment і lifecycle часткове. [#619](https://github.com/fylypovych/vertep/issues/619#issuecomment-7802178700) підтвердив worker/mount guard і policy view на локальних даних, не мережеві SMB права чи реальний Ollama mount.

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
| 27 погоджених рішень, retirement семи deployment-ролей; legacy відокремлено | рішення власника в джерелах #576; E62 — applied plan/inventory; E69 — контрактні перевірки retirement/enrollment; актуальну парність чистого і старого env ще не підтверджено | [#627](https://github.com/fylypovych/vertep/issues/627) ← #599: залишковий переклад IDs image/audio у gpu/voice в schema 2; окремо звірити сумісний зовнішній `active_roles`. #596/#597 — реальні регресії |
| Чиста інсталяція без міграції, основна URL, Wizard/початкові модулі й автоматичний update-check | E79C — автоматизований Wizard; E95 — випуск. ES42 — наявна інсталяція, не чиста | Автоматизований обсяг #617 підтверджено; #596 — чистий NOGPU та реальний systemd, застосовне GPU у #597 |
| Універсальний enrollment, capability dispatch, реальний Worker, старі credentials не заміняють readiness | ES42 показав READY й частковий dispatch; E95L — локальні контракти, не production D10 | #627 — selection; [#633](https://github.com/fylypovych/vertep/issues/633) ← #618: production Dispatcher/CPU із Gateway, retry і terminal state; #596/#597 — вузли та фактична топологія |
| Text Worker Ollama, SMB за фактичними можливостями, межа секретів | ES42 — негативний DELETE 404; E95L — поріг і рольові представлення локально. Правило власника: admin може писати в усіх теках, чужі дані moderator обмежені | #596 — фактичний Text Worker, SMB, межа секретів і update/recreate; #597 — AC3a; #619 історичний доказ |

## §3 · #569 / #487

| Критерій | Статус і доказ або відкритий власник |
|---|---|
| P1 контракти/docs/AGENTS, RBAC і LAB isolation | PARTIAL: E62 зміни коду, E69 контрактні перевірки, джерельна матриця #569; #627/#633 та #596/#597; E79C для завершеного автоматизованого Wizard |
| P2 дочірня реалізація | ПІДТВЕРДЖЕНО EP2 в історичних межах. Новий E70 UI-код не закриває [#628](https://github.com/fylypovych/vertep/issues/628) ← #610: залишаються візуальні пари, теми, розміри, RBAC/i18n/доступність і погодження власника. |
| P3 module/node lifecycle, дані/IDs/references/secrets/approvals/receipts, відсутність дубльованих effects, відновлюваний архів | PARTIAL EN/E69/ES42/ES46; #633 для Dispatcher, Monitoring і restore/Characters; #634 — scope доступу й відновлення кроків Workflow; #596/#597 — збереження даних та наскрізні докази |
| P4 Vertep NOGPU без LAB | PARTIAL EN/ES42; #596 (не зараховувати GPU-enabled ES42 за чистий NOGPU) |
| P5 фізичний GPU | BLOCKED end-to-end: ES28/EG/ES46. [#615](https://github.com/fylypovych/vertep/issues/615#issuecomment-7802176240) — історичні фікстури harness, без фізичних NVIDIA/AMD результатів. #597 — медіаконвеєр/D12/S03, не підміняти smoke |
| P6 застосовна інтеграція з LAB | PARTIAL ES42, див. §4; #596/#597. Vertep приймається окремо без обов’язкового LAB |
| P7 повнота/прозоре перенесення | OPEN #631; не вважати відсутність стенду або закриті історичні Issues доказом |
| P8 приймання власником | OPEN #631; рішення про архітектуру ≠ приймання реалізації, автоматичного/делегованого закриття немає |

## §4 · #570 / #491: LAB окремо від Vertep

| Критерій | Статус/джерело | Чинна перевірка |
|---|---|---|
| L1 окрема VM, автономний запуск; ізоляція БД/Redis/socket/volumes/secrets | ES42 LAB endpoint не доводить ізоляцію; Developer mode не заміняє VM | #596 VM, #597 реальні lease/revoke/VRAM |
| L2 дві панелі, optional підключення; L3 admin-only; L8 HTTPS без SSH-тунелю | ES42 підтвердив LAB SSO/каталог на цій топології; у E69 пройшов hosted `lab-web-e2e`, не доказ окремої VM, RBAC/PKI чи приймання Vertep без LAB | #596, #631 |
| L3а годинна синхронізація, 24 год кеш, відкликання, аудит офлайн-входу; L4 один LAB state/api | Погоджено у #570, цілісного доказу після втрати зв’язку немає | #596, #631 |
| L5 підписаний package/digests, compatibility, Developer mode і явний Ed25519 trust форку | Узгоджено у #570; не PASS за SSO чи локальним тестом | #596 чистий стенд, #597 GPU, §5 |
| L6 live catalog і owner selection; L7 audit/probes | ES42 читання каталогу; #596 не мав конкретного rt-маркера; запуск/журнал/доставка не доведені | #596, #597 S03 |
| AC1 scoped package/grant; AC2 import/hashes/STALE; AC3 dependencies/runner/verdict; AC4 restart/idempotency | PARTIAL код/EN; ES42 каталог, EC тільки контракт S03. Потрібен allowed package→реальний запуск→recovery без дублювання | #596 (#561/#491), #597 (фізичний S03), #631 зведення |
| AC5 expected/actual/identity/hashes; AC6 незалежна підписана перевірка; AC7 owner verdict/owner-only close; AC8 позитивні/негативні інтеграційні tests exact SHA | Відкрите наскрізне підтвердження; EG/EN не засвідчують усі тестові межі або production reviewer; owner acceptance окремо | #596/#597 застосовні VM/GPU докази, #631 рішення; #570 закритий як історичне джерело |

## §5 · #571 / #509: оновлення

| Критерій | Статус і чинний залишок |
|---|---|
| Версії, підписані релізи, exact-SHA CI (#510) | #510 closed/completed — історична реалізація. E95 — підписаний runtime/компонент і exact-SHA release-gate; E79C — push зі спільним впливом, усі чотири jobs пройшли. [#629](https://github.com/fylypovych/vertep/issues/629) — бракує незалежного push/PR із пропусками та точного gate для такого SHA; OCI delivery #630 |
| Registry/GitHub sources/trust/cache (#511) | #511 closed/completed — історична реалізація; E95 — факт hosted build/publish, не вимір доставки. [#630](https://github.com/fylypovych/vertep/issues/630) — disposable A/B для незалежної зміни, identity, спільної залежності й бази; digests/bytes/extraction, міжrunner GHCR cache та rebuild/pull/recreate; #596 — trust, підпис і сумісність на стенді |
| Admin confirmation, dependency order, rollout (#512) | #512 історична реалізація; EN module-update/fencing локально, E69 — контрольовані Fleet jobs. На погоджених фізичних/VM-вузлах ще потрібні dependency order, rollout/drain, promotion/cancel й health gate підписаної збірки: #596/#597 |
| Snapshots/retry/rollback/retention трьох версій (#513) | #513 closed/completed — не фізичний PASS; EN локальні backup/restore, ES42 тільки dry-run для видалення, E69 — hosted bootstrap/persistence acceptance. #633 і #596/#597 — чиста інсталяція, signed restore і recovery; #630 для застосовної delivery-регресії |
| Автономне A/B агента (#514) | #514 історична реалізація; за #571 два локальні слоти й повернення після невдалого локального health-check, не від самого розриву з CORE. #596 — контрольоване відновлення без CORE; OCI A/B #630 не є цим тестом |
| Updates UI, recommendations/journal (#515) | #515 історична реалізація; #596 реальні progress/failure/recovery й healthy після reboot, журнал і кореляція операцій. Не зараховувати UI сам по собі за rollback |

## Межі остаточного приймання

| Незалежна межа | Що лишається |
|---|---|
| Vertep без LAB (чистий CORE NOGPU) | [#596](https://github.com/fylypovych/vertep/issues/596#issuecomment-7737207639): окремо довести чисту інсталяцію без LAB, рознесені ролі/PKI, контрольований restore/rollback/remove на disposable VM і multi-host rollout. ES42 не є чистим NOGPU. |
| Vertep GPU | [#597](https://github.com/fylypovych/vertep/issues/597#issuecomment-7737208187): підписаний фізичний pipeline із trace і digest, S03, D12 і recovery без дублювання. Job 2026-000006 частковий, не доказ готового відео чи фінального SHA. Решту двоваріантного smoke #615 перенесено в #597/D12; він не замінює цей прогін. |
| LAB як окрема VM та опційна інтеграція | §4, #596/#597 за рольовою топологією: ізоляція, RBAC/PKI, офлайн-вхід/відкликання, докази AC1–AC8. LAB не є умовою приймання Vertep без LAB. |
| Owner sign-off за §§1–5 | **OPEN #631:** зафіксувати рішення власника з посиланнями на точні докази; архітектурне рішення, успішний job чи оновлення матриці не є таким погодженням. |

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

**Висновок після E70:** E95 та E79C підтверджують лише зазначені автоматизовані перевірки й публікацію. E96 — лише код. Чиста інсталяція Vertep без LAB, окремий LAB AC1–AC8, фізичний GPU і стендове відновлення лишаються в #596/#597. Залишок реалізації й докази відстежують #627–#630, #633/#634; погодження §§1–5 власником у #631 не зафіксовано. Нових критеріїв не додано.
