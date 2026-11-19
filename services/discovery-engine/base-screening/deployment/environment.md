# Переменные окружения Base Screening

Единственный допустимый префикс runtime-конфигурации — `AELEV_BSS_*`. Старые `AELEV_BASE_SCREENING_*`, `AELEV_CRAWLER_*` и общие прикладные псевдонимы не поддерживаются.

Дополнительные inputs полного HTTPS/mTLS режима перечислены в [.env.example](../.env.example) и [operator-network](operator-network.md). API использует `AELEV_BSS_API_TLS_CERT_FILE` и `AELEV_BSS_API_TLS_KEY_FILE` (overlay задаёт пути server pair); вне явного `local` отсутствие пары закрыто отклоняется. UI имеет отдельные directory/group; API сохраняет `AELEV_BSS_SECRET_GID`. Publisher читает `AELEV_BSS_PRESENTATION_{API,UI}_PROBE_{URL,CA_FILE}`, partial config не разрешает fallback. `AELEV_BSS_TELEMETRY_BIND_ADDRESS`/`AELEV_BSS_TELEMETRY_PUBLIC_PORT` публикуют mTLS ingest sender; runtime `AELEV_BSS_OTLP_HTTP_ENDPOINT` должен адресовать именно достижимый endpoint. Renderer задаёт четыре destination URLs Delivery Gateway без изменения существующих durability settings.

Необязательные `AELEV_BSS_EGRESS_GATEWAY_CA_PATH` и `AELEV_BSS_EGRESS_CLIENT_CERT_PATH` задают пути внутри контейнера к публичным файлам доверия/сертификата. Новый пример выбирает `/run/secrets/egress/ca.crt` и `/run/secrets/egress/client.crt`, соответствующие штатному оператору продления. Без новых параметров Compose сохраняет прежние `ca.pem`/`client.pem`; путь ключа остаётся `/run/secrets/egress/client.key`. Переход не меняет ключ, CA, identity, scope или gateway endpoint; [порядок продления](egress-renewal.md) не передаёт административные материалы runtime.

Отдельные `AELEV_BSS_DELIVERY_RESTART_POLICY`, `AELEV_BSS_SNAPSHOT_RECOVERY_RESTART_POLICY`, `AELEV_BSS_API_RESTART_POLICY`, `AELEV_BSS_CONSUMER_RESTART_POLICY`, `AELEV_BSS_OUTBOX_RESTART_POLICY`, `AELEV_BSS_TRIAGE_RESTART_POLICY`, `AELEV_BSS_POLICY_PROJECTION_RESTART_POLICY`, `AELEV_BSS_UI_RESTART_POLICY`, `AELEV_BSS_STATUS_RESTART_POLICY` и `AELEV_BSS_TELEMETRY_RESTART_POLICY` сохраняют независимые конечные остатки ролей. Для новой установки — `on-failure:3`; при прежних потраченных попытках — только меньший остаток либо `no`. Не восстанавливайте исчерпанный бюджет значением примера. Самостоятельный и общий Compose читают те же параметры владельца; команды Process Control ими не изменяются.

Необязательные `AELEV_BSS_STATUS_IMAGE` и `AELEV_BSS_TOPIC_PROVISIONER_IMAGE` закрепляют образы собственных служебных ролей при переносе существующей установки; пустое значение использует `AELEV_BSS_IMAGE`. Они не изменяют выбор migrator или SQL-ролей и не разрешают обход проверки схемы. [Порядок совместного переноса](../../USER_MANUAL.md#переход-работающего-стенда) требует доступности каждого фактического image ID до остановки.

Обязательные группы:

| Область | Переменные |
|---|---|
| образ и Compose | `AELEV_BSS_COMPOSE_PROJECT`, `AELEV_BSS_IMAGE`, `AELEV_BSS_UI_IMAGE` |
| режим | `AELEV_BSS_ENVIRONMENT`, `AELEV_BSS_HANDOFF_ENABLED`, `AELEV_BSS_LOG_LEVEL` |
| PostgreSQL | `AELEV_BSS_DATABASE_SECRET_ROOT`, файл `url` внутри каталога |
| Kafka runtime | `AELEV_BSS_KAFKA_BOOTSTRAP_SERVERS`, `AELEV_BSS_KAFKA_SECURITY_PROTOCOL`, `AELEV_BSS_KAFKA_GROUP_ID`, `AELEV_BSS_KAFKA_SECRET_ROOT` |
| Kafka deployment | `AELEV_BSS_KAFKA_ADMIN_SECRET_ROOT`, `AELEV_BSS_TOPIC_PARTITIONS`, `AELEV_BSS_TOPIC_REPLICATION_FACTOR`, `AELEV_BSS_TOPIC_MAX_MESSAGE_BYTES`, `AELEV_BSS_TOPIC_MIN_INSYNC_REPLICAS` |
| OIDC/API | `AELEV_BSS_OIDC_ISSUER`, `AELEV_BSS_OIDC_JWKS_URL`, `AELEV_BSS_OIDC_AUDIENCE`, `AELEV_BSS_OIDC_CLIENT_ID`, `AELEV_BSS_OIDC_CA_SOURCE`, `AELEV_BSS_OPERATOR_UI_ORIGINS` |
| UI | `AELEV_BSS_UI_IDENTITY_URL`, `AELEV_BSS_UI_IDENTITY_REALM`, `AELEV_BSS_UI_OIDC_CLIENT_ID`, `AELEV_BSS_UI_IDENTITY_ORIGIN`, `AELEV_BSS_PLATFORM_UI_ORIGIN`, `AELEV_BSS_UI_PUBLIC_PORT` |
| gateway | `AELEV_BSS_EGRESS_GATEWAY_URL`, `AELEV_BSS_EGRESS_SECRET_ROOT`, `AELEV_BSS_EGRESS_NETWORK`, `AELEV_BSS_EGRESS_NETWORK_EXTERNAL` |
| telemetry | `AELEV_BSS_OTLP_HTTP_ENDPOINT`, `AELEV_BSS_TELEMETRY_SECRET_ROOT`, `AELEV_BSS_TELEMETRY_SENDER_IMAGE`, `AELEV_BSS_TELEMETRY_MEMORY_LIMIT`, `AELEV_BSS_TELEMETRY_SUBNET`, `AELEV_BSS_TELEMETRY_UPLINK_SUBNET` |
| Grafana | `AELEV_BSS_GRAFANA_URL`, `AELEV_BSS_GRAFANA_FOLDER_UID`, `AELEV_BSS_GRAFANA_SECRET_ROOT`, `AELEV_BSS_GRAFANA_SECRET_GID` |
| Platform UI | `AELEV_BSS_PRESENTATION_UI_*`, `AELEV_BSS_PRESENTATION_UI_SECRET_ROOT`, `AELEV_BSS_PRESENTATION_UI_ADMIN_ROOT` |

Ограничения чтения и повторов задаются только параметрами `AELEV_BSS_FRONTIER_*`, `AELEV_BSS_ROBOTS_MAX_BYTES`, `AELEV_BSS_TIMEOUT_SECONDS`, `AELEV_BSS_MAX_REDIRECTS`, `AELEV_BSS_LEASE_SECONDS`, `AELEV_BSS_MAX_ATTEMPTS`, `AELEV_BSS_RETRY_SECONDS` и `AELEV_BSS_TECHNICAL_RECHECK_SECONDS`. `AELEV_BSS_WORKER_ID` должен быть уникален для каждой реплики.

`AELEV_BSS_TRIAGE_CONCURRENCY` задаёт от 1 до 32 независимых исполнителей в одном контейнере; по умолчанию один. Число одновременно читающих исполнителей всех реплик необходимо согласовывать с индивидуальным `max_concurrency` разрешения Public Egress Gateway и общим бюджетом провайдера. Интервал обращений к одному хосту и остальные сетевые ограничения не уменьшаются. Необязательный `AELEV_BSS_TRIAGE_IMAGE` закрепляет отдельный совместимый образ только для `triage-worker`; без него используется `AELEV_BSS_IMAGE`. Раздельные `AELEV_BSS_*_IMAGE` не разрешают смешивать схемы: все выбранные роли PostgreSQL и migrator обязаны иметь одинаковые `SCHEMA_HEAD` и SHA-256 цепочки миграций, а рабочее обновление проходит [единый порядок](runbook.md#согласованное-обновление-существующей-поставки) с закреплёнными digest или image ID.

Настроек модели, trainer, evaluation, model lock, translator или прямого translation endpoint в контракте нет. `AELEV_BSS_HANDOFF_ENABLED=false` разрешён только для пассивной проверки/диагностики; при активной обработке значение должно соответствовать принятому плану запуска.

В env передаются пути, адреса и несекретные параметры, но не байты ключей или пароли. Точные файлы и права перечислены в `.env.example` и Compose. Одновременное прямое значение секрета и вариант `*_FILE` закрыто отклоняются.
