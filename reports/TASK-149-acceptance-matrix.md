# TASK-149 / #613 — Підсумкова матриця доказів Vertep §1–§5

**База звірки:** [main 0.0.5.62, `4b3c3214e372826a6d37d5ec0ee315354342e10b`](https://github.com/fylypovych/vertep/commit/4b3c3214e372826a6d37d5ec0ee315354342e10b). Це **VAR-зведення**, не зміна scope, не повтор тестів і не приймання. Статус виконання наведено тільки для конкретного доказу, а не для всього розділу. Закриті джерела лишаються історією, не відкритими власниками.

## Реєстр доказів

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
| 27 погоджених рішень, retirement семи deployment-ролей; legacy відокремлено | рішення власника в джерелах #576; E62 — код applied plan/inventory, без доказу приймання | #599 implementation; #596/#597 реальні регресії |
| Чиста інсталяція без міграції, основна URL, Wizard/початкові модулі й автоматичний update-check | E62/EN не є чистою інсталяцією; ES42 чинна інсталяція | #617 ← #600; #596 чистий NOGPU, застосовне GPU у #597 |
| Універсальний enrollment, capability dispatch, реальний Worker, старі credentials не заміняють readiness | ES42 показав READY й лише частковий dispatch; EN/EG не рознесені вузли | #599, #618 ← #602, #619 ← #609; #596/#597 |
| Text Worker Ollama, SMB за фактичними можливостями, межа секретів | ES42 лише негативний DELETE 404; це не розміщення, SMB чи повна межа | #619; #596/#597 за топологією |

## §3 · #569 / #487

| Критерій | Статус і доказ або відкритий власник |
|---|---|
| P1 контракти/docs/AGENTS, RBAC і LAB isolation | PARTIAL: E62 зміни коду, джерельна матриця #569; #599/#617/#618/#619, #596/#597 |
| P2 дочірня реалізація | ПІДТВЕРДЖЕНО EP2; статус не переноситься на решту P |
| P3 module/node lifecycle, дані/IDs/references/secrets/approvals/receipts, відсутність дубльованих effects, відновлюваний архів | PARTIAL EN/ES42/ES46; #618 для restore/Characters, #596/#597 для наскрізних доказів |
| P4 Vertep NOGPU без LAB | PARTIAL EN/ES42; #596 (не зараховувати GPU-enabled ES42 за чистий NOGPU) |
| P5 фізичний GPU | BLOCKED end-to-end: ES28/EG/ES46; #615 ← #606 (VHS), #597 |
| P6 застосовна інтеграція з LAB | PARTIAL ES42, див. §4; #596/#597. Vertep приймається окремо без обов’язкового LAB |
| P7 повнота/прозоре перенесення | OPEN #613; не вважати відсутність стенду або закриті історичні Issues доказом |
| P8 приймання власником | OPEN #613; рішення про архітектуру ≠ приймання реалізації, автоматичного/делегованого закриття немає |

## §4 · #570 / #491: LAB окремо від Vertep

| Критерій | Статус/джерело | Чинна перевірка |
|---|---|---|
| L1 окрема VM, автономний запуск; ізоляція БД/Redis/socket/volumes/secrets | ES42 LAB endpoint не доводить ізоляцію; Developer mode не заміняє VM | #596 VM, #597 реальні lease/revoke/VRAM |
| L2 дві панелі, optional підключення; L3 admin-only; L8 HTTPS без SSH-тунелю | ES42 підтвердив LAB SSO/каталог на цій топології, не весь RBAC/PKI | #596, #613 |
| L3а годинна синхронізація, 24 год кеш, відкликання, аудит офлайн-входу; L4 один LAB state/api | Погоджено у #570, цілісного доказу після втрати зв’язку немає | #596, #613 |
| L5 підписаний package/digests, compatibility, Developer mode і явний Ed25519 trust форку | Узгоджено у #570; не PASS за SSO чи локальним тестом | #596 чистий стенд, #597 GPU, §5 |
| L6 live catalog і owner selection; L7 audit/probes | ES42 читання каталогу; #596 не мав конкретного rt-маркера; запуск/журнал/доставка не доведені | #596, #597 S03 |
| AC1 scoped package/grant; AC2 import/hashes/STALE; AC3 dependencies/runner/verdict; AC4 restart/idempotency | PARTIAL код/EN; ES42 каталог, EC тільки контракт S03. Потрібен allowed package→реальний запуск→recovery без дублювання | #596 (#561/#491), #597 (фізичний S03), #613 зведення |
| AC5 expected/actual/identity/hashes; AC6 незалежна підписана перевірка; AC7 owner verdict/owner-only close; AC8 позитивні/негативні інтеграційні tests exact SHA | Відкрите наскрізне підтвердження; EG/EN не засвідчують усі тестові межі або production reviewer; owner acceptance окремо | #596/#597 застосовні VM/GPU докази, #613 рішення; #570 закритий як історичне джерело |

## §5 · #571 / #509: оновлення

| Критерій | Статус і чинний залишок |
|---|---|
| Версії, підписані релізи, exact-SHA CI (#510) | #510 closed/completed — історичний implementation. На .61 [Component releases](https://github.com/fylypovych/vertep/actions/runs/49508955576/job/152419599640) не опублікувався через старий LAB тег. E62 код #611, але hosted selective run і success gate на точному SHA відкриті #611; OCI delivery #612 |
| Registry/GitHub sources/trust/cache (#511) | #511 closed/completed — не live PASS E62. #612 — незалежні rebuild/pull/recreate, фактичні bytes/extraction, міжrunner GHCR cache; #596 — підпис, сумісність, відхилення невідомого ключа/форк. Образові digests нового запуску не подані |
| Admin confirmation, dependency order, rollout (#512) | #512 історична реалізація; EN module-update/fencing локально, не multi-host rollout/health gate на підписаній збірці. #596/#597 |
| Snapshots/retry/rollback/retention трьох версій (#513) | #513 closed/completed — не фізичний PASS; EN локальні backup/restore, ES42 тільки dry-run для видалення. #596/#597 і #612 для застосовної delivery-регресії |
| Автономне A/B агента (#514) | #514 історична реалізація; не підміняти A/B runtime recovery OCI-порівнянням A/B. #596 — контрольовані переривання та recovery/read-back |
| Updates UI, recommendations/journal (#515) | #515 історична реалізація; #596 реальні progress/failure/recovery й healthy після reboot, журнал і кореляція операцій. Не зараховувати UI сам по собі за rollback |

**Висновок:** актуалізовано матрицю та відповідальних. Не прийнято §§1–5 як пакет. Реальні відкриті межі: #596 (чистий CORE без GPU, disposable remove/rollback, ізольована LAB VM і наскрізні інтеграції), #597 (підписаний фізичний GPU pipeline/S03 з trace/digests), #611/#612 (hosted CI / OCI вимір). Власник окремо приймає результат і закриває Issue. Нових критеріїв не додано.
