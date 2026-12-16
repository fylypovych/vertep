# #617 · Перший запуск CORE

`tests/test_first_run_module_reconcile_browser_e2e.py` відкриває зібрану
Angular-панель у Chromium, використовуючи реальні HTTP-маршрути CORE
(`/api/setup`, `selection`, `complete`, `module-progress`) на loopback.
Штатна фонова задача `provision_initial_modules()` встановлює й активує
модулі. Тест не викликає `activate()` і не підміняє відповідей API.

- Вибір усіх чотирьох модулів: зберігаються права, один пункт
  «Моніторинг» включає служби метрик і журналів у план, модулі лишаються
  INSTALLED до готовності Worker, після його звіту переходять в ACTIVE/READY,
  а в тимчасовому PostgreSQL доступні всі чотири схеми.
- Контрольована відмова self-test Storyboard: майстер показує причину, а
  решта модулів доходять до ACTIVE/READY.
- Explicit empty: майстер зберігає порожні права й вибір, не додає
  Monitoring у план і не встановлює жодного з чотирьох модулів.
- Повторне відкриття налаштованого Wizard не подає повторний
  `/api/setup/complete` і не змінює записи встановлення чи прогресу.

На межах тесту підмінено host executor і Redis probe; реальний
PostgreSQL обслуговує health і міграції. Monitoring відповідає на окремому
loopback HTTP endpoint, а Worker реєстрація, heartbeat і module inventory є
синтетичними вхідними спостереженнями для штатного readiness/reconciler.
Це не Docker, mTLS/enrollment, реальні служби Monitoring, host systemd або
стендовий PASS. Стендовий повтор лишається в #596.

Поруч виконуються `test_first_run_root_browser_e2e.py` для входу з кореневої
URL та `test_bootstrap_setup_gate.py` для контракту запуску update-check.
Команди з `vertep-update-check.service` у локальному тесті дають рівно один
POST після готовності CORE, а за тривалої недоступності POST відсутній і
є видима помилка. Зовнішні виклики обмежені тайм-аутами; запуск unit на
реальному host systemd не зараховувався.
Критерій AC6 описано в `docs/installation.md`.
