# Підписаний контракт runtime-релізу Vertep

> Статус: чинний | Аудиторія: розробник | Канон: [AGENTS.md](../AGENTS.md) §2.12–§2.17.

## Місце в релізі

Повноцінний Release (див. `versioning.md`) обов'язково містить `vertep-runtime-<VERSION>.tar.gz` (docker-compose файли, `manifest.json`, `config/deployment-services.json`, `deployment-plan.py`, `update-agent.py`, `vertep` CLI, SBOM, systemd units, monitoring-конфіг), manifest з SHA-256 і підписом, checksums, SBOM, Docker images з immutable digests. Git tag `<VERSION>` ставиться лише після green build/test і вказує на build-commit. `Source code (zip/tar.gz)` від GitHub runtime-пакетами не є. Підпис — секрет `RUNTIME_SIGNING_PRIVATE_KEY`.

Контракт версії 2 є єдиним джерелом правди для Bootstrap Installer, Update Agent і перевірки релізу. Він криптографічно зв’язує номер та послідовність релізу з файлами, переліком системних компонентів і модулів, контейнерними образами, сумісністю API/бази даних і CycloneDX SBOM.

## Обов’язкові гарантії

- кожен файл має SHA-256 і точний розмір;
- кожен сервіс у системному компоненті або модулі має незмінний container digest;
- перелік сервісів і профілів виконання збігається з підписаним файлом `config/deployment-services.json`;
- SBOM входить до файлового inventory та перевіряється за SHA-256;
- `release_sequence` захищає від повторного відтворення старого релізу;
- контракт містить версії Core API, Worker API, схеми бази даних і стратегію міграції;
- Bootstrap передає Compose лише образи у формі `reference@sha256:digest`.

Для нового контракту Bootstrap завантажує з mirror файли за шляхами з підписаного manifest. Він перевіряє розмір і SHA-256 кожного файла перед застосуванням пакета.

## Створення SBOM

```bash
python scripts/generate-sbom.py \
  --image-lock images.json \
  --version 0.0.0.12 \
  --output bundle/sbom.cdx.json
```

`images.json` формується release pipeline після побудови й публікації образів. У репозиторій не можна записувати вигадані digest.

## Створення контракту

```bash
python scripts/runtime-contract.py build \
  --artifact-root bundle \
  --version 0.0.0.12 \
  --sequence 12 \
  --image-lock images.json \
  --private-key release-private.pem \
  --rollback-safe \
  --output manifest.json
```

Приватний ключ зберігається поза репозиторієм. Публічний ключ постачається через довірений bootstrap і процедуру ротації offline-root metadata.

## Перевірка

```bash
python scripts/runtime-contract.py validate manifest.json \
  --artifact-root bundle \
  --public-key release-public.pem
```

Перевірка завершується помилкою, якщо файл змінено, системний компонент або модуль посилається на образ без digest, SBOM відсутній, контракт прострочений або RSA-підпис неправильний.
