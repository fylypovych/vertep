<p align="center">
  <img src="docs/assets/banner.svg" alt="Vertep — фабрика короткого відео з віртуальними персонажами" width="100%">
</p>

<p align="center">
  <a href="https://github.com/fylypovych/vertep/releases/latest"><img src="https://img.shields.io/github/v/release/fylypovych/vertep?label=%D1%80%D0%B5%D0%BB%D1%96%D0%B7&color=10B981" alt="Останній реліз"></a>
  <a href="https://github.com/fylypovych/vertep/actions/workflows/ci.yml"><img src="https://github.com/fylypovych/vertep/actions/workflows/ci.yml/badge.svg?branch=main" alt="Стан CI"></a>
  <a href="https://github.com/fylypovych/vertep/actions/workflows/browser-e2e.yml"><img src="https://github.com/fylypovych/vertep/actions/workflows/browser-e2e.yml/badge.svg?branch=main" alt="Стан браузерних тестів"></a>
  <img src="https://img.shields.io/badge/Ubuntu%20Server-24.04%20%7C%2026.04-059669" alt="Ubuntu Server 24.04 або 26.04">
</p>

<p align="center">
  <a href="#встановлення">Встановлення</a> ·
  <a href="#як-це-працює">Як це працює</a> ·
  <a href="#модулі">Модулі</a> ·
  <a href="docs/README.md">Документація</a> ·
  <a href="CHANGELOG.md">Історія змін</a>
</p>

---

**Vertep** проводить відео від ідеї до публікації: пише сценарій, малює кадри, озвучує, монтує й публікує. Ви погоджуєте результат на ключових етапах у вебпанелі або Telegram.

Система працює на ваших серверах. Мовні моделі, генератори зображень і голосу підключаються через спільний інтерфейс, тож їх можна замінювати без переробки самої системи.

## Можливості

| Можливість | Що дає |
| --- | --- |
| 🎭 **Персонажі та бренди** | Характер, голос, зовнішність і база знань кожного персонажа. Доступ модераторів обмежено їхніми брендами. |
| 🎬 **Повний цикл відео** | Сценарій, розкадровка, зображення, озвучення, монтаж і версії з правками. |
| ✅ **Погодження** | Сценарій, кадри й готове відео можна затвердити або повернути на доопрацювання. |
| 📣 **Публікація** | Telegram, YouTube, TikTok, Facebook, Instagram і Threads, одразу або за розкладом. |
| 🖥️ **Кілька серверів** | Задачі розподіляються між вузлами за їхніми можливостями. Підтримуються NVIDIA та AMD. |
| 🔄 **Безпечні оновлення** | Підписані релізи, резервна копія перед оновленням і відкат у разі помилки. |

## Як це працює

```mermaid
flowchart LR
    A([Ідея]) --> B[Сценарій ✅] --> C[Розкадровка<br/>і кадри ✅] --> D[Голос] --> E[Монтаж ✅] --> F([Публікація])
```

✅ — етапи, на яких ви погоджуєте результат або повертаєте його на доопрацювання.

**CORE** керує завданнями, чергою, погодженнями й доступом, але сам нічого не генерує. Роботу виконують **вузли**: сервери, на яких запущено Worker і потрібні модулі.

```mermaid
flowchart TB
    UI[Вебпанель] --> CORE
    TG[Telegram] --> CORE
    CORE["<b>CORE</b><br/>завдання · черга · погодження · доступ"]
    CORE --- DB[(PostgreSQL<br/>Redis)]
    CORE --> T[Текст<br/>Ollama]
    CORE --> G[Зображення й відео<br/>ComfyUI]
    CORE --> V[Голос<br/>TTS]
    CORE --> M[Монтаж<br/>FFmpeg]
    CORE --> P[Публікація]
```

Докладніше: [архітектура](docs/architecture.md), [шлях відео](docs/content-pipeline.md), [вузли](docs/nodes-and-capabilities.md).

## Встановлення

Потрібен **Ubuntu Server 24.04 або 26.04** із systemd. На сервері виконайте:

```bash
curl -fsSL https://raw.githubusercontent.com/fylypovych/vertep/main/bootstrap.sh | sudo bash
```

1. Інсталятор підготує Docker, завантажить підписаний реліз і перевірить його.
2. Відкрийте надруковану адресу `https://SERVER-IP:8443`.
3. Майстер першого запуску запропонує створити новий CORE або приєднати сервер до наявного.

Відеокарта для CORE не потрібна. Вона потрібна вузлам, які створюють зображення й відео.

> [!NOTE]
> Початковий TLS-сертифікат локальний, тому браузер попередить про нього. Як додати сертифікат до довірених, описано у [встановленні](docs/installation.md).

> [!IMPORTANT]
> На Ubuntu 26.04 AMD ROCm не встановлюється автоматично: сумісний драйвер потрібно налаштувати заздалегідь.

## Модулі

Модулі додають функції до CORE. Адміністратор керує ними у вебпанелі.

| Модуль | Для чого |
| --- | --- |
| **Characters** | Персонажі, їхні референси, книги й пам'ять |
| **Character Engine** | Поведінка та розвиток персонажів |
| **Brands** | Бренди, канали та спільний контент |
| **Storyboard** | Перегляд розкадровок |
| **Text · Image · Audio** | Генерація тексту, зображень і голосу на вузлах |
| **Publisher** | Публікація в соцмережі та фотодописи |
| **Telegram** | Діалоги, команди й погодження через бота |
| **Monitoring** | Історія стану, метрики та сповіщення |
| **Real Tests** | Перевірки стенда на реальному обладнанні |

Вебпанель і резервне копіювання постачаються разом із системою.

## Обслуговування

Щоденна робота й оновлення виконуються у вебпанелі. Для діагностики на сервері є команда `vertep`:

| Команда | Дія |
| --- | --- |
| `vertep status` | Показати стан системи |
| `vertep update` | Оновити до нового релізу |
| `vertep recover` | Відновити роботу після збою |
| `vertep rollback` | Повернути попередню версію |
| `vertep remove` | Видалити Vertep із сервера |

Докладніше: [оновлення](docs/update-system.md), [резервні копії](docs/backup-restore.md), [безпека](docs/security.md), [видалення](docs/removal.md).

## Для розробників

<details>
<summary><b>Локальний запуск</b></summary>

<br>

```bash
python -m pip install -r requirements.txt
python scripts/generate-env.py
docker compose up --build
```

CORE відкриється на `http://localhost:8080`. Файл `.env` містить секрети, не додавайте його в Git. Для справжньої генерації потрібні Worker і моделі.

</details>

<details>
<summary><b>Тести</b></summary>

<br>

```bash
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

Частині тестів потрібні PostgreSQL, Redis, Docker або FFmpeg. Подробиці — у [тестуванні](docs/testing.md).

</details>

<details>
<summary><b>Структура репозиторію</b></summary>

<br>

| Шлях | Вміст |
| --- | --- |
| `core/` | CORE: завдання, черга, API |
| `worker/`, `adapters/` | Виконання задач і підключення моделей |
| `modules/`, `publishers/` | Модулі та платформи публікації |
| `web-v2/` | Вебпанель на Angular |
| `deploy/`, `docker/`, `installer/`, `scripts/` | Встановлення, образи й службові інструменти |
| `lab/` | Ізольована лабораторія розробки |
| `tests/` | Автоматичні тести |
| `docs/`, `releases/` | Документація та нотатки до версій |

</details>

Перед внесенням змін прочитайте [правила репозиторію](AGENTS.md) і [порядок випуску версій](docs/agent-rules/release.md). Задачі ведуться в [GitHub Issues](https://github.com/fylypovych/vertep/issues).
