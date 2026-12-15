# Character Engine CE5: локальні доменні компоненти

Розробка #539 у feature-гілці. Це **не** оголошення, що модуль встановлено або що підключено Characters, LLM, Telegram чи живі профілі.

- `evolution.py` — детерміновані обмежені зміни чотирьох груп, абсолютний добовий бюджет, фіксовані фундаментальні цінності, узгоджені межі захищених рис, авторизовані докази та дедуплікація подій. Проєкції емоцій і пріоритету не надають дозволу на дії.
- `memory.py` — локальний відбір пам’яті до входу моделі. До читання тексту перевіряє область і відкликання джерела. Ранжування лексичне, без векторного бекенда. Політика, поточна репліка й недовірений текст пам’яті розділені.
- `simulation.py` — чистий розрахунок часових сегментів, старіння і чернеток циклів. Для завершеної поведінки потрібен транзакційний серверний checkpoint і планувальник; саме завантаження модуля не запускає задачі.
- `cognition.py` і `ce5_runtime.py` — підготовка дозволеного контексту, перевірка відповіді, звірка ревізії та підготовка плану запису. Відкликані докази чи зміна політики блокують результат. Немає зовнішньої відправки, автоматичного виконання намірів або сліпого повтору невизначеної відправки.
- `postgres_store.py` — параметризований repository для вже існуючої схеми CE4 з ін’єкцією з’єднання та довіреної області. Не підключений до демо чи Gateway. Міграція m001 пройшла окремий тест, але це не є наскрізним тестом цього repository. Для CE5 окремі `m002_ce5_turns.sql` і `ce5_postgres.py` додають обмежений scoped snapshot, CAS ревізії та атомарну квитанцію без промптів і зовнішніх дій. У PostgreSQL 17.12 обидві міграції пройшли окремий SQL-прогін у single-user режимі без сокетів: дві області, один ID події в різних областях, відхилення дубля й rollback. На `75c21c5` обидва Python-адаптери перевірено через PostgreSQL 17.12 у приватному Unix-сокеті: ізоляція, ідемпотентність, stale CAS і атомарний rollback. Після логічного відновлення всі рядки у шести синтетичних таблицях збіглися. Це не штатний резервний цикл Vertep.

## Доказ CE4, на якому ґрунтується CE5

[Коміт cc98e45](https://github.com/fylypovych/vertep/commit/cc98e4576bef9ca50449b61aee8a3f4a1ab3adb8) перевірено на одноразовій ізольованій інсталяції Docker/WSL із синтетикою. Образ зібрано з digest-прикріпленої бази; в приватній тестовій мережі під обмеженнями Worker він дав 200 для `/health` та авторизованого `/status`, без публікації портів. PostgreSQL 17: виконано m001 у відокремленій БД; підтверджено дві області з однаковим ID, відмову коміту без ревізії 0 і атомарний rollback. Тимчасові ресурси видалено. Це не тест активації підписаного пакета реальними Supervisor/Gateway, OCI публікацію не робили.

## Межі приймання

Для завершення потрібні штатна підписана активація, модельна інтеграція, CE5 у штатному runtime та резервне відновлення через Vertep. Обмежений дозвіл нижче стосується лише читання ідентичності Characters; він не відкриває знання чи записи. Для приймання використовуйте наявного тестового персонажа з ізольованим синтетичним станом. Не замінювати ці перевірки локальною заглушкою або внутрішнім результатом reducer.

## Офлайн-границі пакування і виконання

- `simulation_runtime.py` додає еталонний журнал **в пам’яті**: scoped CAS, повтор квитанції без нової події, атомарний checkpoint і дедуплікацію чернеток циклів. Це не постійне сховище чи запущений планувальник.
- `ce6_preflight.py` приймає лише обмежені синтетичні пакети і карантинні метадані з незалежно наданою SHA-256. Видає лише метадані й не дозволяє активацію. Реальні пакети не завантажуються і для приймання не потрібні.
- `packaging/bundle_source.py` формує детерміновані непідписані вхідні байти для CE4 (m001) або вузького CE5 (m001+m002 і лише читання ревізії). Це не підпис, не виробничий пакет і не підтвердження сумісності. Не змішуйте його із ZIP персонажа та не обходьте блокування `packaging.check package`.


### Обмежений доступ до ідентичності персонажа

Лише запит від автентифікованого користувача до оголошеного GET-маршруту
Character Engine створює внутрішній короткоживучий дозвіл CORE на один бренд,
одного персонажа й один інстанс модуля. Під час читання CORE повторно перевіряє
права користувача та погодження модуля. Назовні повертаються тільки ID, назва,
бренд і прапорці активності. Навіть якщо власник має адмінську роль, виклик
Characters використовує звичайний доступ на читання в межах одного бренду.
Дозвіл не передається браузеру, не надає доступу до prompt, знань, файлів,
чужих брендів, інших маршрутів або операцій запису.

### Private Text execution (optional #539 extension)

The private turn adapter uses a distinct CORE route, never the ordinary
durable Jobs endpoint. CORE accepts it only from a READY Character Engine
module whose manifest declares Text and whose private Text permission the
owner approved. The dispatcher selects an opted-in Worker with a READY Text
instance under the existing capability and lease rules. A Worker calls its
explicitly configured local Ollama origin, with no external-provider fallback,
proxy, or request-body tracing. Use a private, trusted origin configured not
to record prompts; use the protected Worker channel across hosts.

The CORE exchange holds content transiently, not in the workflow database,
checkpoint or task history. The caller receives a completed answer once.
Expiry, revocation or process restart can lose the result and do not cause
automatic replay. The module DB reserves each scoped operation before
dispatch and stores only digests, revision and expiry in that reservation.
This does not authorize creating a conversation or reading Characters memory;
a live scoped turn authorizer is still required. The loopback contract tests
use synthetic requests and an Ollama-compatible fixture, not a deployed model.

### One Engine, two character modes

Mode is stored by brand and character, shared by that character's private
conversations. Simple is the default. The bot can remember explicit
`/remember …` entries and recall scoped runtime memories, but cannot apply
proposals or advance the simulator. The same runtime memory and history are
kept in advanced mode. An administrator may switch mode using the module's
mode endpoint; a mode epoch change invalidates pending writes. On resumption
the simulator rebases its clocks without increasing age during the pause.
Advanced mode permits the existing CE5 reducers and simulation under scoped
evidence and budgets; it does not skip any per-character authorization.
The canonical Characters #506 store is separate and is not copied into
Engine memory. Its currently approved profile-only grant does not authorize
reading or writing canonical knowledge.

### One authority for memory in both modes

The live text adapter now asks #506 for one bounded projection: approved
canon and the selected dialogue's acquired memories, labelled by source.
`/remember …` appends an immutable acquired entry in #506, not a local
Engine copy, and cannot edit the canon or promote the entry. Dialogue history
remains the transcript, not the knowledge source. CORE issues a short-lived,
single-scope grant per trusted Telegram update; the bot may not use it to
run arbitrary searches, borrow another dialogue, or write a different event.
An unavailable or unapproved memory source is not replaced with the old
Engine-local memory. Existing private memory is not moved without a separate
migration decision.
