# Character Engine: джерело пакета модуля Vertep

Це **не пакет для встановлення**. Локальний синтетичний стенд описано в [README CE4](../README.md); його HTTP-сервер, UI, SQLite, тестовий токен та ZIP персонажа не є частинами пакета модуля. Не передавайте цей JSON в Installer або Gateway, не додавайте його до каталогу і не підставляйте довільний image digest.

`module-manifest.source.json` фіксує форму Application Module 2.0 за контрактом CORE з commit `41c59596fa50acd76331b90a804075e5ab1d2826` (0.0.5.66). Це джерело для майбутньої збірки, а не підтвердження сумісності з 0.0.5.66 або мінімальної версії CORE. Модуль `character_engine` окремий від `characters`; не змішуйте написання `character_engine` і `character-engine`, бо вони відображаються в одну схему PostgreSQL. `placement.target: any` не означає автоматичне розміщення: для Application Module потрібен один явно обраний власник, без GPU як обовʼязкової вимоги.

З кореня checkout:

```sh
python -m modules.character_engine.packaging.check check
python -m modules.character_engine.packaging.check package
```

Перша команда звіряє незаповнене джерело та перевіряє, що фактичний парсер CORE відхиляє Application Module без контейнера. Друга навмисно завершується з кодом 2: не читає ключів, не викликає Docker і не створює артефактів. Це не CI workflow для публікації.

## Випуск модуля

Character Engine — окремий модуль, як Бренди чи Персонажі. Його версія — у
`modules/character_engine/VERSION`, запис — у `config/components.json`
(`character_engine`). Після зміни `modules/character_engine/**` з новою версією
workflow **Component releases** збирає образ рушія (хешовані wheels, закріплений
базовий образ, збірка без мережі, preflight і smoke), потім `release_input.py`
формує пакет із точними міграціями, UI та digest образу. Пакет підписується
ключем видавця `vertep-modules-1`, перевіряється довіреним ключем і публікується
як реліз `character_engine.<версія>` (`package.json`, `package.json.sha256`).

Пакет підтримує CORE від `0.0.6.41` до `0.0.9.99` (`CORE_MIN` / `CORE_MAX` у
`release_input.py`), тому новий реліз CORE не робить установлений рушій
несумісним. Установлений рушій оновлюється з цього джерела в «Оновленнях».

Перед підготовкою пакета перевіряються маніфести Characters і Text. Для
Characters потрібні версія від `0.0.4.24`, API персонажів і пам'яті `1.0`
та міграція спільної пам'яті `m004_conversation_memory`. Рушій декларує
залежність від цього модуля; читання профілю й доступ до пам'яті проходять
через чинні вузькі дозволи. Загальний Characters API не додається до
`requires`, оскільки це також надало б прямий доступ через Gateway.
Text надає можливість виконання `text_generation` через CORE та Worker,
а не окремий API Gateway. Перевірка вихідного маніфеста Text не гарантує
наявності готового Worker: його готовність перевіряється під час виконання.

Реліз CORE не збирає рушій: `scripts/fetch-character-engine-package.sh` бере
найновіший опублікований пакет модуля, перевіряє підпис і сумісність із цією
версією CORE та кладе його в образ CORE для майстра першого запуску. Якщо
сумісного пакета немає, CORE випускається без пропозиції рушія в майстрі.
