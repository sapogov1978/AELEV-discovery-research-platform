# Discovery Research Platform

Discovery Research Platform (DRP) is a domain-neutral product for defining web research scope, acquiring authoritative domain inputs, screening public web material in independent stages, and publishing versioned research packages for downstream consumers.

DRP is a general-purpose research and discovery platform. It is not a trading, investment, financial-market, market-data, portfolio, capital-allocation, brokerage, or order-execution system; its build contains no contracts, services, runtime roles, or application semantics for those purposes. A downstream consumer chooses its own research objective outside the product boundary.

The repository contains the complete infrastructure composition, Research Management, and Discovery Engine. It deliberately excludes every unrelated application-domain subsystem from the source platform.

## Product areas

- `services/infrastructure` provides Kafka, PostgreSQL, MinIO, Keycloak, SPIRE, observability, controlled public egress, translation, and the operator shell.
- `services/research-management` owns research policy and exact operator-selected targets.
- `services/discovery-engine` contains the independent `zone-ingestion`, `base-screening`, `advance-screening`, and `deep-screening` stages.
- `docs` contains the standalone vision, axioms, architecture, APIs, ADRs, and audit evidence.

## Быстрый локальный запуск

Для первого запуска нужны Git, Docker Engine с Compose 2.24.4 или новее, Python 3.11 или новее и OpenSSL. Репозиторий не содержит секретов или состояния: локальный bootstrap создаёт их в исключённых из Git владельческих каталогах, не печатает пароли и не перезаписывает существующую установку.

```sh
git clone https://github.com/sapogov1978/discovery-research-platform.git
cd discovery-research-platform
./drp up
```

После сообщения `DRP is ready` откройте `https://127.0.0.1:18082`. Локальный сертификат выпущен локальной CA, поэтому новый браузер может один раз запросить подтверждение доверия. Имя пользователя — `platform-operator`, пароль находится только на вашей машине в `services/infrastructure/platform-ui/secrets/provision/operator-password`.

```sh
./drp status
./drp down
```

`./drp up` проверяет инструменты, создаёт локальную конфигурацию и PKI, собирает образы, поднимает инфраструктуру, выполняет владельческие миграции и provision-задачи, запускает API, UI и издателей состояния и проверяет доступность всех шести продуктовых экранов. Команда идемпотентна; подробный план без изменений показывает `./drp plan`.

LLM-модели, модельные worker-роли Advance/Deep Screening и Translator API/очереди/worker не запускаются. Их вычислительные станции подключаются отдельно владельцем; без них интерфейсы и управление продуктом работают, а зависящая от модели обработка остаётся недоступной. Этот профиль предназначен для локальной проверки продукта и не заменяет production-допуск, внешнюю PKI, закреплённые digest, резервное копирование и эксплуатационные grants.

Установщики моделей Windows уже находятся в Git: [Index-Translate-9B](models/Index-Translate-9B/Установить.cmd), [Qwen3-8B](models/Qwen3-8B/Установить.cmd), [Qwen3.8-Max](models/Qwen3.8-Max/Установить.cmd). После клонирования или извлечения полного ZIP репозитория откройте папку модели и дважды нажмите **Установить.cmd**. Первый запуск сам подготавливает Python и внутренние файлы; отдельно запускать сборщик или создавать скрипты не требуется. [Инструкция оператора](models/README.md) не требует знания назначения модели; [подготовка адресного подключения](docs/operations/model-stations.md) остаётся отдельным действием владельца.

## Архитектура и аудит

Нормативная архитектура содержит [канонический маршрут ADR](docs/adr/CANONICAL.md), [полный реестр ADR](docs/adr/INDEX.md), [API-контракты](docs/api/index.md), [исполняемую трассируемость](docs/audit/TRACEABILITY.md), [модель угроз](docs/security/threat-model.md) и [решение о локальном quickstart](docs/adr/20261102-0010-local-product-quickstart.md). См. также [границу продукта](docs/audit/SCOPE.md), [происхождение](docs/audit/PROVENANCE.md), [проверки](docs/audit/VALIDATION.md) и [состояние устранения замечаний аудита](docs/audit/REMEDIATION.md).

## Локальный pre-commit

Репозиторий хранит собственный [pre-commit hook](.githooks/pre-commit), который перед коммитом выполняет `graphify update .`, блокирует коммит при ошибке и добавляет обновлённые основные артефакты `graphify-out/` в Git index. Установка выполняется один раз для этого клона:

```sh
tools/install_git_hooks.sh
```

Hook закрыто отказывает при наличии незастейдженных структурных файлов, потому что Graphify читает рабочее дерево целиком и иначе граф мог бы описывать не тот снимок, который попадает в коммит. Для диагностического обхода существует `GRAPHIFY_SKIP_PRECOMMIT=1`, но он не должен использоваться для обычной доставки. Семантическое извлечение из документов и изображений остаётся явным полным запуском Graphify: unattended-hook обновляет структурный кодовый слой без внешнего LLM.
