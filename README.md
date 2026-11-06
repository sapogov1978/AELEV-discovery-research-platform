# Discovery Research Platform

Discovery Research Platform (DRP) is a domain-neutral product for defining web research scope, acquiring authoritative domain inputs, screening public web material in independent stages, and publishing versioned research packages for downstream consumers.

DRP is a general-purpose research and discovery platform. It is not a trading, investment, financial-market, market-data, portfolio, capital-allocation, brokerage, or order-execution system; its build contains no contracts, services, runtime roles, or application semantics for those purposes. A downstream consumer chooses its own research objective outside the product boundary.

Репозиторий содержит прикладной продукт: Research Management и Discovery Engine. Каноническая инфраструктура находится в отдельном [Platform Infrastructure](https://github.com/sapogov1978/AELEV-platform-infrastructure), а необходимый закреплённый выпуск получается автоматически при первом запуске. [Порядок работы с отдельными репозиториями](docs/operations/multiple-repositories.md) описывает установку, общий экземпляр и обновление.

## Product areas

- `services/infrastructure` — исключённая из Git локальная материализация проверенного инфраструктурного выпуска; собственные исходники этого репозитория здесь не хранятся.
- `services/research-management` owns research policy and exact operator-selected targets.
- `services/discovery-engine` contains the independent `zone-ingestion`, `base-screening`, `advance-screening`, and `deep-screening` stages.
- `docs` contains the standalone vision, axioms, architecture, APIs, ADRs, and audit evidence.

## Быстрый локальный запуск

Для первого запуска нужны Git, Docker Engine с Compose 2.24.4 или новее, Python 3.11 или новее и OpenSSL. Для доступа к закрытому выпуску инфраструктуры один раз авторизуйтесь через GitHub CLI: `gh auth login` с доступом к обоим репозиториям. Репозиторий не содержит секретов или состояния: локальный bootstrap создаёт их в исключённых из Git владельческих каталогах, не печатает пароли и не перезаписывает существующую установку.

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

`./drp up` получает и проверяет точный инфраструктурный пакет, вызывает установщик его владельца, подготавливает локальную конфигурацию, собирает образы, выполняет прикладные миграции и provision-задачи и проверяет доступность шести продуктовых экранов. Команда идемпотентна; план без изменений показывает `./drp plan`. `./drp deps` отдельно получает зависимость без Docker. `./drp down` останавливает только DRP; инфраструктура продолжает работать для остальных потребителей и останавливается отдельно её владельцем.

LLM-модели, модельные worker-роли Advance/Deep Screening и Translator API/очереди/worker не запускаются. Их вычислительные станции подключаются отдельно владельцем; без них интерфейсы и управление продуктом работают, а зависящая от модели обработка остаётся недоступной. Этот профиль предназначен для локальной проверки продукта и не заменяет production-допуск, внешнюю PKI, закреплённые digest, резервное копирование и эксплуатационные grants.

Установщики моделей Windows уже находятся в Git: [Index-Translate-9B](models/Index-Translate-9B/Install.cmd), [Qwen3-8B](models/Qwen3-8B/Install.cmd), [Qwen3.8-Max](models/Qwen3.8-Max/Install.cmd). После клонирования или извлечения полного ZIP репозитория откройте папку модели и дважды нажмите **Install.cmd**. Первый запуск сам подготавливает Python и внутренние файлы; отдельно запускать сборщик или создавать скрипты не требуется. [Инструкция оператора](models/README.md) не требует знания назначения модели; [подготовка адресного подключения](docs/operations/model-stations.md) остаётся отдельным действием владельца.

## Архитектура и аудит

Нормативная архитектура содержит [канонический маршрут ADR](docs/adr/CANONICAL.md), [полный реестр ADR](docs/adr/INDEX.md), [API-контракты](docs/api/index.md), [исполняемую трассируемость](docs/audit/TRACEABILITY.md), [модель угроз](docs/security/threat-model.md) и [решение о локальном quickstart](docs/adr/20261102-0010-local-product-quickstart.md). См. также [границу продукта](docs/audit/SCOPE.md), [происхождение](docs/audit/PROVENANCE.md), [проверки](docs/audit/VALIDATION.md) и [состояние устранения замечаний аудита](docs/audit/REMEDIATION.md).

## Локальный pre-commit

Репозиторий хранит собственный [pre-commit hook](.githooks/pre-commit), который перед коммитом выполняет `graphify update .`, блокирует коммит при ошибке и добавляет обновлённые основные артефакты `graphify-out/` в Git index. Установка выполняется один раз для этого клона:

```sh
tools/install_git_hooks.sh
```

Hook закрыто отказывает при наличии незастейдженных структурных файлов, потому что Graphify читает рабочее дерево целиком и иначе граф мог бы описывать не тот снимок, который попадает в коммит. Для диагностического обхода существует `GRAPHIFY_SKIP_PRECOMMIT=1`, но он не должен использоваться для обычной доставки. Семантическое извлечение из документов и изображений остаётся явным полным запуском Graphify: unattended-hook обновляет структурный кодовый слой без внешнего LLM.
