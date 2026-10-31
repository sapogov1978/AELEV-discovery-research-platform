# Руководство: Секреты Zone Ingestion

Каталог хранит только локально доставленные удостоверения и закрытые настройки владельца; Git игнорирует всё содержимое кроме этого файла.

- `database/` содержит `url`, публичную `ca.crt` и клиентские `client.crt`/`client.key` роли `zone_ingestion`;
- `object-storage/` содержит проверенную публичную `ca.crt` MinIO и файлы `access-key`/`secret-key` точного S3-полномочия;
- `kafka/` содержит `ca.crt`, `client.crt` и `client.key` runtime identity при `SSL`; локальный `PLAINTEXT` использует пустой каталог, но не пустые env-пути;
- `kafka-admin/` содержит отдельные `ca.crt`, `client.crt` и `client.key` одноразовой deployment identity, ограниченной созданием и чтением конфигурации трёх topics владельца; постоянные процессы этот каталог не монтируют;
- `icann/czds-credentials.json` содержит учётную запись ICANN CZDS и монтируется только worker;
- `identity/ca.crt` содержит проверенную публичную CA Keycloak;
- `egress/` содержит `ca.pem`, `client.pem` и `client.key` точной workload identity worker.
- `status/` содержит отдельные `publisher.crt`, `publisher.key`, `shell-ca.crt`, `identity-ca.crt` и созданный provisioning-процессом `client-secret`; `status-admin/` доступен только одноразовым `oidc-provision` и `status-provision` и содержит `admin-user`/`admin-password` действующей deployment identity Keycloak.
- `telemetry/client/` содержит `sender-ca.crt`, `runtime.crt` и `runtime.key` для mTLS-записи структурированных журналов и трасс постоянных ролей в собственный sender;
- `telemetry/sender/` содержит отдельные `sender.crt`/`sender.key`, `sender-ca.crt`, `local-write-ca.crt`, `local-write.crt`/`local-write.key`, `central-ca.crt`, `central-write.crt`/`central-write.key`, `local-query-ca.crt` и `local-query.crt`/`local-query.key`; собственный Prometheus и устойчивый sender не используют identity другого сервиса;
- `grafana/grafana-ca.crt` содержит публичную цепочку Grafana, а `grafana/token` — отдельный токен service account уровня Viewer с `Edit` только в папке `zone-ingestion`; он монтируется исключительно одноразовому `dashboard-publisher`.

Закрытые ключи, строки подключения, S3-полномочия, CZDS credentials, token и client secret не копируются в `.env`, образ, документацию, команды или журналы. В production их доставляет утверждённый secret store или workload identity agent; локальные исходные каталоги имеют режим `0750`, публичные сертификаты и доступные группе входные материалы — `0640`, а Grafana token — `0600` или `0640`. Одноразовый Compose-preparer без сети копирует PostgreSQL identity в service-owned volume с владельцем runtime и режимом `0600`; рабочие процессы монтируют эту копию read-only. Том `status-data` содержит долговечные UUID/sequence/ожидающие байты издателя, а `telemetry-data` — неподтверждённые пакеты и местную Prometheus TSDB; оба резервируются отдельно от канонической PostgreSQL.
