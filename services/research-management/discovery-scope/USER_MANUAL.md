# Руководство оператора «Области исследования»

## Независимый HTTPS операторских ролей

Полные local/distributed режимы выбирают одни owner recipes: `compose.yml`, `deployment/compose.database-network.yml`, `deployment/compose.operator-network.yml`, `deployment/compose.instance-resources.yml`. Для каждой роли/реплики задаются отдельные project, credentials, CIDR и journal roots; роли запускаются по одной через `--no-deps` после своих prerequisites. Образец новых публичных inputs — [operator-network.env.example](deployment/operator-network.env.example). API/UI images должны пройти собственный exact-source/release gate; пример не выдаёт admission. Прежний base local HTTP profile остаётся отдельной совместимостью.

API получает только свой `server.crt/key` через `AELEV_DSC_API_TLS_DIRECTORY_SOURCE`, UI — свою пару через `AELEV_DSC_UI_TLS_DIRECTORY_SOURCE`. Regular private key имеет `0600` и владельца runtime UID: 10001 для API, 101 для UI; каталоги доступны только соответствующему runtime. Публичный `AELEV_DSC_OPERATOR_TRUST_DIRECTORY_SOURCE` содержит `api-ca.crt`, `ui-ca.crt` с доступными для роли правами (например, каталог `0755`, файлы `0644`); чужих private keys там нет. У API/UI сертификатов есть SAN опубликованного endpoint и IP 127.0.0.1 для собственного TLS probe. IP API route дополнительно требует DNS SAN из `--api-server-name` для Nginx. Сертификат telemetry sender содержит имя `localhost`, используемое его внутренним `remote_write`, и внешнее имя/IP этого sender; keys local-write/query/central-write остаются его отдельными identities.

Сгенерируйте новую публичную конфигурацию только из файлов этого владельца:

```sh
python3.13 src/discovery_scope/operator_network.py \
  --api-url https://scope-api.node.example:18187 \
  --api-server-name scope-api.node.example \
  --ui-url https://scope-ui.node.example:18089 \
  --identity-url https://identity.node.example:18443 \
  --platform-ui-url https://shell.node.example:18082 \
  --delivery-url https://delivery.node.example:14318 \
  --observability observability --ui-template ui/nginx.conf \
  --output /operator/generated/scope-network-v1
```

Root из `--output` назначается `AELEV_DSC_OPERATOR_CONFIGURATION_ROOT`. Browser origins должны совпадать с собственными UI build arguments и OIDC redirects. Render не выпускает credentials, повтор принимает только те же bytes; изменённый адрес требует новой явно выбранной directory generation. Whole-directory binds сохраняют конфигурацию/TLS внутри соответствующей роли. UI получает `ui/default.conf`, sender — только `sender/` с HTTPS scrape и explicit central destinations. Внутренний localhost remote_write принадлежит одному sender bundle, а межролевые связи всегда используют опубликованные endpoints.

UI `/healthz` остаётся живостью Nginx, `/readyz` проверяет доступность собственного API; upstream trust/route/SQL failure даёт 503 готовности без перезапуска живого UI. API `/healthz` не использует SQL; `/readyz` проверяет его schema. Publisher API/UI probes используют заданные HTTPS/CA и bounded responses без proxy/redirect; outbox состояние читается по тому же API origin. Probe outbox `OFFLINE` не скрывается, даже когда API/UI доступны. Продвижение очереди, OIDC browser login, central delivery и полный установщик имеют отдельные gates. [План с официальными основаниями](../../../docs/audit/scope-operator-network-plan-20261119.md) и [HTTP parity](../../../docs/audit/scope-http-parity-20261119.md) задают границы этих проверок.

## Сетевая PostgreSQL

Полный локальный и распределённый профили подключают SQL-роли к существующему HA-кластеру Platform Infrastructure по [ADR-0098](../../../docs/adr/20261009-0098-clustered-infrastructure-postgresql.md). Владелец сохраняет собственные логическую базу, SQL-роль, миграции, историю и backup; физический кластер и его server-side TLS остаются инфраструктурной capability. [Клиентский рецепт](deployment/compose.database-network.yml) объединяется с `compose.yml` и не создаёт SQL-сервер. Прежняя одиночная БД ограниченного management quickstart не входит в полный каталог размещения.

У каждой инкарнации собственный входной `AELEV_DSC_DATABASE_SECRET_ROOT` с четырьмя файлами: `url`, `ca.crt`, `client.crt`, `client.key`. Файл `url` содержит полный SQLAlchemy/libpq DSN `postgresql+psycopg` с собственными username/password/database, всеми опубликованными адресами кластера и соответствующими портами, `sslmode=verify-full`, `target_session_attrs=read-write` и путями `sslrootcert=/run/secrets/database/ca.crt`, `sslcert=/run/secrets/database/client.crt`, `sslkey=/run/secrets/database/client.key`. Для нескольких адресов используйте стандартные query-параметры `host=node-a,node-b,node-c` и `port=15432,25432,35432`; в распределённом режиме у каждого узла свои объявленные hostname/port. Это штатный выбор writable узла libpq, без локального proxy или переписывания адресов.

Рецепт явно выбирает `AELEV_DSC_DATABASE_URL_FILE=/run/secrets/database/url`. После этого endpoint берётся только из подготовленного файла; ошибочный, отсутствующий, доступный группе, чужой по SQL-владельцу либо ослабляющий TLS/writer selection DSN закрыто отклоняется. Прежние host/port/password настройки сохранены для совместимости quickstart. Секретный URI и ключи не добавляются в Git, env-значения, CLI или журналы.

На узле конкретной инкарнации перед её запуском выполняют `discovery-scope-database-client-identity-preparer`. Задача без сети собственным закреплённым образом сервиса проверяет пару ключа/сертификата и подготавливает только четыре файла в project-scoped нативный том с UID `10001` и режимами `0700/0600`; runtime монтирует его read-only. Повтор сохраняет актуальный leaf, привязывает неизменяемые URI/CA/key по SHA-256 и закрыто отклоняет чужой либо частично записанный том; записи и marker устойчиво фиксируются перед завершением. Каждой роли/реплике назначают отдельные credentials, Compose project и том; общий межузловой диск и совместное размещение самостоятельных ролей не нужны. Задайте свободную локальную `AELEV_DSC_DATABASE_NETWORK_SUBNET` для маршрутизируемой клиентской сети. Команда одного подготовленного экземпляра:

```sh
docker compose --env-file .env -f compose.yml -f deployment/compose.database-network.yml --profile provision run --rm --no-deps discovery-scope-database-client-identity-preparer
```

Полный workflow отдельно объявляет инфраструктурный provision только собственной БД/роли, готовность HA-кластера, клиентскую подготовку каждой инкарнации, мигратор и затем SQL runtime. Установка и успешный SQL не выдают `RESUME`. Обновление не удаляет данные, не меняет пароль и не сбрасывает recovery budget. Продление/отзыв leaf, admission внешнего issuer и восстановление имеют собственные gates; изменение исходного файла не считается подтверждением активации подготовленного удостоверения.

Файл `test/compose.database-tls.yml` и `test/database-network/` — только изолированная SQL/TLS-фикстура. Она позволяет проверить опубликованный порт, отказ неверных сертификатов, hostname, пароля и read-only узла, но не заменяет кластерный runtime, синхронную репликацию, fencing или платформенный E2E.

Официальные основания: [libpq multi-host и выбор writable узла](https://www.postgresql.org/docs/17/libpq-connect.html#LIBPQ-MULTIPLE-HOSTS), [передача fallback hosts SQLAlchemy](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#specifying-multiple-fallback-hosts), [проверка hostname/CA и клиентская TLS-пара](https://www.postgresql.org/docs/17/libpq-ssl.html). Полное независимое размещение и ограниченный quickstart сохраняют разные области приёмки.

## Подготовка

Скопируйте `.env.example` в локальный `.env`, создайте отдельные каталоги секретов БД, рабочего Kafka-клиента, административной Kafka-задачи, status publisher, OIDC CA и telemetry sender, затем подготовьте mTLS-удостоверения доставки метрик. Runtime получает только публичную CA Keycloak и конечные `sender`, `local-query`, `local-write` и `central-write` identities; административные реквизиты Keycloak доступны только одноразовой provision-задаче, закрытые ключи CA остаются у оператора, удостоверения соседних сервисов не переиспользуются. `.env` и секреты не добавляются в Git. Для локального PLAINTEXT-брокера каталоги Kafka остаются пустыми, но не заменяются фиктивными ключами.

Для новой установки оставьте `AELEV_DSC_EXISTING_VOLUMES_EXTERNAL=false`. При повторном подключении уже созданных владельческих томов задайте `true`; это использует те же физические имена и не создаёт пустую замену данным.

## Запуск

```sh
docker compose --env-file .env --profile provision run --rm discovery-scope-oidc-provision
docker compose --env-file .env --profile provision run --rm discovery-scope-status-provision
docker compose --env-file .env --profile provision run --rm discovery-scope-telemetry-data-init
docker compose --env-file .env --profile provisioning build discovery-scope-topic-provisioner
docker compose --env-file .env --profile provisioning run --rm --no-deps discovery-scope-topic-provisioner
docker compose --env-file .env --profile ui config --quiet
docker compose --env-file .env --profile ui up -d --build
```

Первая задача создаёт или сверяет только публичный клиент `discovery-scope-ui`, PKCE S256, audience `discovery-scope` и роль `discovery.scope.operator` для существующего `platform-operator`. Интерфейс по умолчанию доступен на `http://127.0.0.1:18089`, API — на `http://127.0.0.1:18187`. UI выполняет собственный OIDC-flow; Platform UI использует общую SSO-сессию, но не передаёт свой token. Начальное состояние `INTERNET` не меняет прежний маршрут Discovery.

## Изменение настройки

Выберите режим, введите полный список целей по одной в строке и основание изменения. Целью может быть весь сайт `https://example.com/` или точное пространство общей платформы `https://t.me/world_science_news`; путь сохраняется. Query и fragment запрещены, поскольку не образуют устойчивую область, credentials, IP literal и некорректные DNS-имена также отклоняются. Повтором считается только идентичная точная цель: два разных канала одного origin остаются двумя записями. Сохранение заменяет список целиком. В объединённом режиме запись направляется прямо в Deep Screening и перекрывает предыдущие решения только для своего `target_id`, не для соседних путей.

## Проверка

```sh
curl --fail http://127.0.0.1:18187/readyz
curl -i http://127.0.0.1:18187/scope  # ожидается 401 без владельческого token
```

Предметный снимок проверяйте через вошедший UI либо авторизованный клиент с точной audience и ролью. Ненулевой `unpublished_events` допустим только кратковременно. Если outbox недоступен, команды остаются сохранёнными, но новое состояние нельзя считать доставленным в Deep Screening.
