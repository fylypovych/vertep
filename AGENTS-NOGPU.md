# AGENTS-NOGPU.md — реальна перевірка IR Vertep без GPU

Інструкція для стендового виконавця `ir.* NOGPU`. Спершу прочитати [AGENTS.md](AGENTS.md) і [правила стенда (§17)](docs/agent-rules/stand.md): допуск, цикл, докази, вердикти й коментарі описано там. Нижче — лише відмінності NOGPU.

## Що означає NOGPU

`NOGPU` **не означає**, що достатньо mock, unit-тестів або ноутбука. IR може вимагати реальний сервер/VM, Docker, systemd, multi-host, PostgreSQL, clean install, live external service, мережу, update/rollback, backup/restore, power-loss чи інші фізичні умови — рівно відповідно до AC.

## Допуск

- Перевіряти тільки `ir.* NOGPU`. Не виконувати GPU-частину змішаного сценарію як NOGPU. Якщо критерій потребує реального GPU, зафіксувати невідповідність класифікації та запросити рішення власника, не змінюючи Issue самостійно.

## Типові реальні сценарії (лише за наявності відповідних AC)

- Чиста інсталяція CORE та First Run Wizard; перевірка URL і доступності з клієнтської мережі.
- Docker/systemd startup, restart/recovery, health-check, доступність API та БД.
- Multi-host network, приєднання універсальних вузлів та їхні capabilities, автентифікація, таймаути, відновлення з'єднання.
- Update Manager/Agent, rollback, retention, журналювання.
- Backup/restore і fault injection тільки на одноразовому стенді та за прямим дозволом.
- Live external integrations із тестовими credentials і явним дозволом; жодної непогодженої публікації.

## Приклад стартового доручення

> Прочитай AGENTS.md, docs/agent-rules/stand.md і AGENTS-NOGPU.md. Перевір тільки IR #<номер> на цьому дозволеному NOGPU-стенді. Спочатку визнач реальні вимоги до середовища і безпеку. Без push, release, створення/закриття/редагування Issues, reboot чи деструктивних тестів без окремого дозволу. Причини FAIL виправ локально. Якщо були зміни, додай підсумковий коментар лише в цьому IR. Для кожного AC надай PASS/FAIL/BLOCKED та відтворювані докази.
