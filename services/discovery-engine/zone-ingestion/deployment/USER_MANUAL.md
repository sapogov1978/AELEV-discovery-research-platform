# Руководство: Развёртывание Zone Ingestion

## Независимый telemetry sender

Выберите прежние `compose.yml`, `deployment/compose.operator-network.yml` и дополнительный `deployment/compose.telemetry-network.yml` для нужного sender instance. Существующий operator renderer готовит HTTPS Prometheus scrape, API/UI/ingress transport не изменяется. Новый [env example](telemetry-network.env.example) добавляет только `AELEV_ZIS_TELEMETRY_BIND_ADDRESS`, `AELEV_ZIS_TELEMETRY_HTTP_PORT`, `AELEV_ZIS_TELEMETRY_CONFIGURATION_ROOT`, `AELEV_ZIS_TELEMETRY_DELIVERY_ORIGIN`. Bind — явный IP назначенного узла; published port1–65535 уникален в inventory. Delivery origin содержит HTTPS authority без credentials/path/query/fragment; его DNS/SAN, маршрут и CA настраиваются явно. Имена Docker services не являются fallback.

Из каталога Zone Ingestion выполните offline подготовку:

```sh
python deployment/prepare_telemetry_network.py --environment-file /absolute/private/zone.env --output-directory /absolute/private/generated-telemetry
```

Рабочий env и output parent принадлежат оператору. Output directory0700 содержит только `sender.local.json`0600: меняются ровно четыре прежних Delivery destinations, не scrape/rules/credentials/journal/limits/retry/embedded loopback. Точный repeat сохраняет bytes/mtime; partial/foreign/drift/symlink закрыто отклоняются без перезаписи или удаления. Код не читает ключи и не обращается к сети, provider API, issuer или Docker.

В prepared workflow файл передаётся прежним `preparations.private_files` как `secrets/telemetry-configuration/sender.local.json` с mode0640; `TELEMETRY_CONFIGURATION_ROOT` указывает на absolute `workspace/secrets/telemetry-configuration` своей инкарнации. Существующий SDK сохраняет executor GID, который должен совпадать с `AELEV_ZIS_TELEMETRY_SECRET_GID` sender. Runtime UID10001, private key purposes и старые mounts сохраняются. GID mismatch требует существующего owner identity-delivery handoff; SDK permissions и file access не расширяются. Прежние operator-generated Prometheus file/public CA доставляются по их существующему контракту.

После собственной telemetry-data-init канонический SDK запускает одну роль с `--no-deps`; workflow DAG не стартует скрыто API или соседнюю копию. Проверка подготовленного env из собственного каталога:

```sh
docker compose --env-file .env --file compose.yml --file deployment/compose.operator-network.yml --file deployment/compose.telemetry-network.yml config --quiet
```

Это проверка модели, не текущей доставки. Sender/API/Delivery network edges и достоверная телеметрия проверяются общим manager-owned workflow. Profile не меняет backend routes Delivery и не возобновляет предметные процессы/очереди.

`zone-ingestion` разворачивается из одного неизменяемого подписанного образа по digest: одноразовые `migrator`, `topic-provisioner` и `dashboard-publisher`, постоянные `api`, `worker`, `publisher` и принадлежащая сервису техническая ячейка Prometheus/устойчивой доставки. Backend и UI собираются только из собственного каталога; общая техническая Python-библиотека, набор UI-компонентов и сгенерированный контрактный каталог поступают как версионированные service-local артефакты с SHA-256. Локальный Docker Compose не является production-оркестратором.

Сервис имеет статус продукта `PRODUCTION_READY`: поддерживаемое локальное развёртывание и функциональные ворота завершены. Требования этого документа становятся обязательными воротами включения после выбора конкретной внешней production-платформы и не утверждают, что такая платформа уже существует.

## Внешние зависимости

По [ADR-0114](../../../../docs/adr/20261012-0114-infrastructure-public-egress-gateway.md) REGULAR egress предоставляет самостоятельный инфраструктурный gateway. Zone Ingestion хранит свою декларацию exact ICANN hosts/POST paths, workload identity и внешние credentials; провайдер не содержит ICANN или имени потребителя в исходниках/default config. Platform default-deny разрешает worker только HTTPS endpoint gateway и нужные зависимости; общий сетевой namespace с worker и direct fallback запрещены. Миграция и одобрение прав — в [руководстве владельца](../USER_MANUAL.md#подключение-инфраструктурного-gateway).

- отдельная база PostgreSQL 17, принадлежащая только сервису;
- отдельный S3 bucket для единственной текущей нормализованной ревизии каждой
  зоны; сервису разрешено удалять точный прежний ключ и все его object versions
  только после подтверждённой публикации замены;
- принадлежащая сервису декларация Kafka topics `discovery.domain-delegation-deltas.v1`, `discovery.domain-delegation-lifecycle.v1` и `discovery.domain-delegation-snapshots.v1` с явными partitions, replication factor, неизменными `retention.ms=-1` и `retention.bytes=-1` и лимитом сообщения 8 MiB; отдельная deployment identity ограничена их созданием и чтением конфигурации, рабочая identity — только необходимыми операциями публикации, а identity операторского API — `Describe`, `DescribeConfigs` и `Read` этих точных topics без фиксации offsets;
- право `Read` и собственная consumer group только для принадлежащего Deep Screening topic `discovery.temporary-zone-files.v1`; Zone Ingestion не создаёт этот topic и не получает право записи в него;
- OIDC issuer с точной аудиторией `zone-ingestion`;
- базовые именованные сети с контролируемым выходным маршрутом;
- persistent spool для worker, выдерживающий перезапуск и размер крупнейшего разрешённого zone file;
- централизованное хранилище секретов, метрики, журналы и аудит.

Ни одна из этих зависимостей не включается sidecar-контейнером в deployment сервиса. Управляемые Kafka и OIDC могут совместно использоваться другими сервисами, но credentials, ACL, база, bucket и пути worker остаются отдельными.

## Порядок выпуска

1. Платформа проверяет digest, Cosign, SLSA provenance, SPDX и анализ уязвимостей образа.
2. Secret store выдаёт раздельные полномочия workload по SPIFFE identity, включая ограниченную Kafka deployment identity `topic-provisioner`, рабочую identity publisher и read-only identity `zone-ingestion-topic-inspector` операторского API.
3. Migration Job с доступом только к PostgreSQL выполняет `alembic upgrade head` и завершается успешно.
4. `topic-provisioner` создаёт отсутствующие topics из декларации владельца, сверяет топологию и конфигурацию существующих и завершается успешно; рабочие workloads не получают его credentials.
5. Запускаются `api`, `publisher` и `temporary-zone-consumer`; readiness API обязан подтвердить точный Alembic head, а consumer — иметь доступ только к входному topic и своей группе.
6. `worker` запускается после проверки S3, Kafka, mTLS gateway, CZDS grant, свободного spool и резервного копирования.
7. Постоянные роли отправляют ограниченные структурированные журналы и OTLP/HTTP-трассы по mTLS в собственный устойчивый sender; его Prometheus собирает метрики, а ограниченная identity публикует версионированную панель в папку владельца Grafana.
8. После выпуска проверяются `/healthz`, `/readyz`, `/metrics`, `GET /publication`, `GET /topics`, ограниченное чтение одного сообщения через `/topics/{topic_name}/messages`, лаг outbox, доставка рядов с `owner_id="zone-ingestion"`, панель Grafana, доступность канонического объекта и отсутствие прав reader на чужой topic, запись и административные операции.

Rollback схемы автоматически не выполняется. Откат приложения разрешён только к образу, совместимому с уже применённым Alembic head; иначе создаётся новая исправляющая миграция.

## Конфигурация

Полный перечень и владельцы параметров приведены в
[`environment.md`](environment.md). Значения секретов не хранятся в Git, Kubernetes manifest или постоянном env-файле. Нечувствительная конфигурация версируется отдельно от образа.

## Масштабирование и отказоустойчивость

`api` допускает несколько реплик за ingress. `publisher` и `worker` можно перезапускать без потери состояния благодаря PostgreSQL/outbox и checkpoint; горизонтальное масштабирование разрешается только после отдельной проверки lease/claim поведения на реальной зоне. До неё production использует по одной реплике каждого процесса. Для API задаётся PodDisruptionBudget; worker spool закрепляется за сохраняемым volume, а не за ephemeral root filesystem.

PostgreSQL и bucket резервируются согласованно. Восстановление считается успешным только после `verify-restored-state`, полного SHA-256 и проверки outbox. RPO, RTO, размер spool, quota bucket и retention мониторинга задаются платформенным runbook до включения расписания CZDS. Резервная копия может иметь собственную историю, но рабочий bucket после восстановления содержит только текущий полный объект каждой зоны.

## Ворота допуска

- production namespace имеет default-deny ingress/egress;
- worker не имеет прямого выхода в интернет и проходит сетевой сценарий из `services/discovery-engine/zone-ingestion/test/run-kind-network-e2e.sh`;
- API, worker, publisher, migrator и topic-provisioner имеют разные identities и минимальные сетевые пути;
- CZDS credentials доступны только worker; S3 delete для точного устаревшего
  ключа доступен publisher, но не API или migrator;
- Kafka consumers подключаются к принадлежащим Zone Ingestion topics, не к его сети или хранилищу; их состав и порядок не входят в deployment сервиса;
- аварийная остановка не удаляет PostgreSQL, bucket или spool;
- backup/restore и два последовательных реальных CZDS цикла подтверждены.
