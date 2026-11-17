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
git clone https://github.com/sapogov1978/AELEV-discovery-research-platform.git
cd AELEV-discovery-research-platform
./drp up
```

После сообщения `DRP is ready` откройте `https://127.0.0.1:18082`. Локальный сертификат выпущен локальной CA, поэтому новый браузер может один раз запросить подтверждение доверия. Имя пользователя — `platform-operator`, пароль находится только на вашей машине в `services/infrastructure/platform-ui/secrets/provision/operator-password`.

```sh
./drp status
./drp down
```

`./drp up` получает и проверяет точный инфраструктурный пакет, вызывает установщик его владельца, подготавливает локальную конфигурацию, собирает образы, выполняет прикладные миграции и provision-задачи и проверяет доступность шести продуктовых экранов. Команда идемпотентна; план без изменений показывает `./drp plan`. `./drp deps` отдельно получает зависимость без Docker. `./drp down` останавливает только DRP; инфраструктура продолжает работать для остальных потребителей и останавливается отдельно её владельцем.

Существующая инфраструктура 1.1.6 переводится на закреплённую 1.1.7 явно: `./drp deps --upgrade-from dependencies/infrastructure/1.1.6.lock.json`. Выпуск инфраструктуры прошёл собственные CI 26/26, clean-room 12/12 и независимую проверку. Он содержит опись независимых ролей, владельческие node execution/artifact contracts, исправления initial SPIRE/telemetry inputs и подготовки только выбранных capabilities. Отдельный SSH-fencer имеет подписанный digest и native AMD64/ARM64 admission; новый transport не включается этим обновлением. Проверка прежних исходников, журнал продолжения и откат сохраняют локальные настройки и данные; контейнеры не перезапускаются. Порядок обновления и восстановления описан в [операторском руководстве](docs/operations/multiple-repositories.md#явное-обновление-зависимости).

Opaque compute providers, зависимые worker-роли Advance/Deep Screening и Translator API/очереди/worker не запускаются. Поставщики подключаются отдельно владельцем; без них интерфейсы и управление продуктом работают, а зависящая от compute обработка остаётся недоступной. Этот профиль предназначен для локальной проверки продукта и не заменяет production-допуск, внешнюю PKI, закреплённые digest, резервное копирование и эксплуатационные grants.

Общая поставка пяти репозиториев закреплена в `dependencies/platform.lock.json`. [Preflight source artifacts, подписей и inventory](docs/api/platform-preflight.md) проверяет оба каталога и объявленное local/distributed размещение на Python 3.13 с Cosign 3.1.4. Его результат сохраняет `ready_to_start=false`; выполнение всех владельческих процедур и полный E2E пока остаются отдельными незавершёнными этапами.

Локальный кандидат установщика [готовит нативные owner images](docs/api/platform-build.md), [доставляет предоставленные private env inputs в рабочие каталоги узлов и исполняет owner workflow](docs/api/platform-workflow.md), [подключает прежний SPIRE bootstrap через local/SSH SDK](docs/api/platform-bootstrap.md). Действующий lock 1.1.7 закрыто отклоняет отсутствующие новые APIs. Генерация конфигурации/PKI, image admission, readiness и полный запуск всей платформы ещё не завершены; образ и successful command сами по себе не дают production ready.

По решению владельца от 16 ноября физическая приёмка на разных компьютерах вынесена в [TODO-MVP](TODO-MVP.md#физически-распределённая-приёмка) и не блокирует текущий production-ready допуск. Требования независимого размещения, обоих автоматических режимов и остальные функциональные/recovery gates сохраняются; их завершение не заявлено одним этим уточнением.

Вычислительные провайдеры поставляются отдельно как непрозрачные immutable images и не входят в этот репозиторий. DRP хранит только владельческие task contracts, expected release digest и безопасные station entries; модель, веса, движок, prompts, SDK, обучение и provider credentials принадлежат поставщику. Порядок подключения описан в [операторском руководстве](docs/operations/model-stations.md) и не даёт автоматического `RESUME`.

## Архитектура и аудит

Нормативная архитектура содержит [канонический маршрут ADR](docs/adr/CANONICAL.md), [полный реестр ADR](docs/adr/INDEX.md), [API-контракты](docs/api/index.md), [исполняемую трассируемость](docs/audit/TRACEABILITY.md), [модель угроз](docs/security/threat-model.md) и [решение о локальном quickstart](docs/adr/20261102-0010-local-product-quickstart.md). См. также [границу продукта](docs/audit/SCOPE.md), [происхождение](docs/audit/PROVENANCE.md), [проверки](docs/audit/VALIDATION.md) и [состояние устранения замечаний аудита](docs/audit/REMEDIATION.md).

## Локальный pre-commit

Репозиторий хранит собственный [pre-commit hook](.githooks/pre-commit), который перед коммитом выполняет `graphify update .`, блокирует коммит при ошибке и добавляет обновлённые основные артефакты `graphify-out/` в Git index. Установка выполняется один раз для этого клона:

```sh
tools/install_git_hooks.sh
```

Hook закрыто отказывает при наличии незастейдженных структурных файлов, потому что Graphify читает рабочее дерево целиком и иначе граф мог бы описывать не тот снимок, который попадает в коммит. Для диагностического обхода существует `GRAPHIFY_SKIP_PRECOMMIT=1`, но он не должен использоваться для обычной доставки. Семантическое извлечение из документов и изображений остаётся явным полным запуском Graphify: unattended-hook обновляет структурный кодовый слой без внешнего LLM.
