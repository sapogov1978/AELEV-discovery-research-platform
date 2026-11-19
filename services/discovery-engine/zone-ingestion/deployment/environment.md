# Конфигурация Zone Ingestion

## Полный operator network profile

Следующие нечувствительные inputs обязательны только при выборе `compose.operator-network.yml`; файлы private keys остаются вне env/Git. [Порядок и certificate lifecycle](../USER_MANUAL.md#операторский-сетевой-профиль) сохраняют отдельные credentials каждой инкарнации.

| Роль | Inputs | Назначение |
|---|---|---|
| API | `AELEV_ZIS_API_BIND_ADDRESS`, `AELEV_ZIS_API_PUBLIC_PORT`, `AELEV_ZIS_API_TLS_DIRECTORY_SOURCE`, `AELEV_ZIS_SECRET_GID` | Published HTTPS и собственная server pair; существующая группа API, container paths задаёт recipe |
| UI | `AELEV_ZIS_UI_BIND_ADDRESS`, `AELEV_ZIS_SERVICE_UI_PORT`, `AELEV_ZIS_UI_TLS_DIRECTORY_SOURCE`, `AELEV_ZIS_UI_TLS_SECRET_GID` | Самостоятельный HTTPS UI, прежний CSP и SSE |
| Ingress | `AELEV_ZIS_OPERATOR_BIND_ADDRESS`, `AELEV_ZIS_OPERATOR_HTTP_PORT`, `AELEV_ZIS_OPERATOR_INGRESS_IMAGE`, `AELEV_ZIS_OPERATOR_TLS_DIRECTORY_SOURCE` | Exact admitted Nginx 1.29.1 image, HTTPS и отдельный server key |
| Клиенты | `AELEV_ZIS_OPERATOR_CONFIGURATION_ROOT`, `AELEV_ZIS_OPERATOR_TRUST_DIRECTORY_SOURCE` | Четыре public config files и три CA; server keys сюда не входят |
| Publisher | `AELEV_ZIS_OPERATOR_DESCRIPTION_REVISION`, `AELEV_ZIS_PRESENTATION_API_PROBE_URL`, `AELEV_ZIS_PRESENTATION_UI_PROBE_URL`, `AELEV_ZIS_PRESENTATION_OPERATOR_PROBE_URL` | Явная новая декларация ingress и точные HTTPS probes |

## Остальные параметры владельца

| Процесс | Параметр | Секрет | Назначение |
|---|---|---:|---|
| все | `AELEV_ZIS_ENVIRONMENT` | нет | Для production точное значение `production` |
| все | `AELEV_ZIS_LOG_LEVEL` | нет | Уровень структурированных журналов |
| api, worker, publisher, temporary-zone-consumer | `AELEV_ZIS_OTLP_HTTP_ENDPOINT` | нет | Точный HTTPS endpoint собственного устойчивого sender для OTLP/HTTP журналов и трасс |
| только Compose | `AELEV_ZIS_DATABASE_SECRET_ROOT` | нет | Каталог `url`, CA и клиентской PostgreSQL identity; runtime получает фиксированный `AELEV_ZIS_DATABASE_URL_FILE` |
| worker, temporary-zone-consumer | `AELEV_ZIS_ARTIFACT_MODE` | нет | В production точное значение `s3` |
| worker, temporary-zone-consumer | `AELEV_ZIS_S3_ENDPOINT` | нет | Собственная S3-область |
| worker, temporary-zone-consumer | `AELEV_ZIS_S3_BUCKET` | нет | Bucket текущих полных ревизий; старые объекты физически удаляются |
| только Compose | `AELEV_ZIS_S3_SECRET_ROOT` | нет | Каталог CA и файлов `access-key`/`secret-key`; runtime получает фиксированные пути `_FILE` |
| worker, publisher, temporary-zone-consumer, topic-provisioner, api | `AELEV_ZIS_KAFKA_BOOTSTRAP_SERVERS` | нет | Kafka bootstrap с mTLS-настройкой среды |
| worker, publisher, temporary-zone-consumer, topic-provisioner, api | `AELEV_ZIS_KAFKA_SECURITY_PROTOCOL` | нет | В production только `SSL` |
| только Compose | `AELEV_ZIS_KAFKA_SECRET_ROOT` | нет | Каталог CA и клиентской Kafka identity; runtime-пути закреплены поставкой |
| только Compose | `AELEV_ZIS_KAFKA_ADMIN_SECRET_ROOT` | нет | Отдельный каталог CA и deployment identity одноразового topic-provisioner; постоянные workloads его не монтируют |
| только Compose | `AELEV_ZIS_KAFKA_READER_SECRET_ROOT` | нет | Отдельный каталог CA и read-only identity операторского API; разрешены только `Describe`, `DescribeConfigs` и `Read` точных topics владельца |
| topic-provisioner | `AELEV_ZIS_TOPIC_PARTITIONS` | нет | Число разделов каждого принадлежащего сервису topic в исполняемом профиле |
| topic-provisioner | `AELEV_ZIS_TOPIC_REPLICATION_FACTOR` | нет | Коэффициент репликации каждого принадлежащего topic |
| topic-provisioner | `AELEV_ZIS_TOPIC_MAX_MESSAGE_BYTES` | нет | Topic-level предел сообщения, не меньше 8 388 608 байт |
| topic-provisioner | `AELEV_ZIS_TOPIC_MIN_INSYNC_REPLICAS` | нет | Минимум синхронных реплик, не больше replication factor |
| temporary-zone-consumer | `AELEV_ZIS_TEMPORARY_ZONE_GROUP_ID` | нет | Собственная consumer group входа `discovery.temporary-zone-files.v1` |
| temporary-zone-consumer | `AELEV_ZIS_TEMPORARY_ZONE_MAX_EVENT_BYTES` | нет | Предельный размер полного CloudEvent до проверки контракта; по умолчанию 8 000 000 байт |
| temporary-zone-consumer | `AELEV_ZIS_TEMPORARY_ZONE_POLL_SECONDS` | нет | Интервал чтения входного topic от 0 до 60 секунд |
| worker | `AELEV_ZIS_REGULAR_EGRESS_GATEWAY_URL` | нет | Endpoint самостоятельного инфраструктурного gateway; только HTTPS во всех средах |
| только Compose | `AELEV_ZIS_EGRESS_NETWORK`, `_EXTERNAL` | нет | Имя интерфейса и его владелец: `true` — существующая access-сеть gateway на одном host; `false` — собственная маршрутная сеть к удалённому HTTPS endpoint с обязательным host firewall |
| только Compose | `AELEV_ZIS_EGRESS_SECRET_ROOT`, `AELEV_ZIS_SECRET_GID` | нет | Собственный каталог `ca.pem`, `client.pem`, `client.key` и единая группа чтения identity-файлов; mount read-only |
| worker | фиксированные `/run/secrets/egress/*` | файл | CA gateway и короткоживущая workload identity |
| только Compose | `AELEV_ZIS_ICANN_SECRET_ROOT` | нет | Каталог `czds-credentials.json`, монтируемый только worker |
| worker | `AELEV_ZIS_CZDS_TIMEOUT_SECONDS` | нет | Тайм-аут сетевой операции |
| worker | `AELEV_ZIS_CZDS_METADATA_MAX_BYTES` | нет | Предел ответа метаданных |
| worker | `AELEV_ZIS_CZDS_ZONE_MAX_BYTES` | нет | Предел zone file |
| worker | `AELEV_ZIS_WORKER_POLL_SECONDS` | нет | Частота локального цикла |
| worker | `AELEV_ZIS_DELTA_BATCH_SIZE` | нет | Максимум изменений в batch |
| worker | `AELEV_ZIS_NORMALIZE_CHUNK_RECORDS` | нет | Размер сортируемого chunk |
| temporary-zone-consumer | `AELEV_ZIS_DELTA_BATCH_SIZE`, `AELEV_ZIS_NORMALIZE_CHUNK_RECORDS` | нет | Те же ограничения штатного конвейера нормализации и diff |
| publisher | `AELEV_ZIS_OUTBOX_POLL_SECONDS` | нет | Частота чтения outbox |
| publisher | `AELEV_ZIS_OUTBOX_PAYLOAD_RETENTION_SECONDS` | нет | Защитный интервал до удаления payload подтверждённого события |
| publisher | `AELEV_ZIS_STORAGE_MAINTENANCE_SECONDS` | нет | Частота применения ограниченной политики хранения |
| api | `AELEV_ZIS_OIDC_ISSUER` | нет | Точный внешний issuer |
| api | `AELEV_ZIS_OIDC_JWKS_URL` | нет | Внутренний JWKS endpoint |
| api | `AELEV_ZIS_OIDC_AUDIENCE` | нет | Точное значение `zone-ingestion` |
| api | `AELEV_ZIS_OIDC_CLIENT_ID` | нет | Публичный PKCE client Swagger |
| api | `AELEV_ZIS_OPERATOR_UI_ORIGINS` | нет | Точный список разрешённых origins |
| status-publisher | `AELEV_ZIS_PRESENTATION_UI_*` | нет | Endpoint, identity, стабильный UUID, revision и адреса собственного UI/Swagger |
| только Compose | `AELEV_ZIS_PRESENTATION_UI_SECRET_ROOT` | нет | Отдельная mTLS/OIDC identity издателя; admin-root монтируется только одноразовому provision |
| только Compose | `AELEV_ZIS_TELEMETRY_SECRET_ROOT`, `_SECRET_GID` | нет | Каталоги раздельных runtime-client и sender identities; фиксированные container paths не настраиваются через env |
| telemetry-sender | `AELEV_ZIS_TELEMETRY_SENDER_IMAGE`, `_MEMORY_LIMIT`, `_SUBNET` | нет | Закреплённый универсальный sender, service-local `observability/sender.local.json`, собственные Prometheus/WAL/журнал и непересекающаяся owner-local техническая сеть |
| dashboard-publisher | `AELEV_ZIS_GRAFANA_URL`, `_FOLDER_UID`, `_SECRET_ROOT`, `_SECRET_GID` | нет | HTTPS API Grafana и отдельный scoped token публикации только собственной панели |

Параметры, не перечисленные здесь, не являются частью production-контракта. Административные credentials и опубликованные порты принадлежат самостоятельным компонентам `services/infrastructure/postgresql` и `services/infrastructure/minio`, поэтому отсутствуют в конфигурации приложения; конкретные роли, bucket и права создаёт задача владельца, не корневой каталог потребителей. Собственный Compose закрепляет runtime-пути gateway внутри `/run/secrets/egress`, оператор задаёт локальный каталог удостоверения. В Kubernetes сертификаты доставляет workload identity agent. Точные REGULAR hosts/POST paths находятся в [декларации Zone Ingestion](../config/egress-grant.json.example), отдельно одобряемой оператором; сертификат не заменяет разрешение.

Секретные PostgreSQL URL, S3 key/secret и ICANN CZDS credentials принимаются только из файлов в собственных secret roots; прямые env-значения закрыто отклоняются. Для PostgreSQL вне `local` принимаются только `sslmode=require`, `verify-ca` или `verify-full`; для S3 и OIDC требуется HTTPS, для Kafka — `SSL` с клиентским сертификатом. Фиксированные container paths не являются параметрами production-развёртывания.
