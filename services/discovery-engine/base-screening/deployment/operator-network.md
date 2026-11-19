# Независимый операторский транспорт Base

Полный режим использует одинаковые HTTPS/mTLS контракты при размещении на одном или разных узлах. Базовый `compose.yml` остаётся ограниченным локальным профилем. Optional [overlay](compose.operator-network.yml) относится к существующим API, UI, status publisher и telemetry sender; доменные сообщения остаются в Kafka. Он не запускает обработку и не выдаёт credentials.

## Основания и scope

До реализации проверены история исходного AELEV и DRP, действующие recipes и полный scope; [план с прогнозом 3–5 часов и конфликтами](../../../../docs/audit/base-operator-network-plan-20261119.md). Более поздний [ADR-0015](../../../../docs/adr/20261113-0015-independent-component-placement.md) требует независимого размещения каждой роли и уточняет прежнюю co-location sender. [API](../../../../docs/api/base-screening-admin.md) и [health contract](../../../../docs/api/health-readiness.md) сохраняются.

Server TLS на существующем Uvicorn основан на [его настройках](https://uvicorn.dev/settings/#https) и [проверке пары Python SSL](https://docs.python.org/3.13/library/ssl.html#ssl.SSLContext.load_cert_chain). HTTPS upstream Nginx использует [обязательную проверку CA/имени](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_ssl_verify). Default `set` остаётся до [rewrite break](https://nginx.org/en/docs/http/ngx_http_rewrite_module.html#break). Scrape использует [Prometheus TLS configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#tls_config). Публикация порта и замещение local dependencies следуют [Compose ports](https://docs.docker.com/reference/compose-file/services/#ports) и [merge/reset](https://docs.docker.com/reference/compose-file/merge/). OTLP endpoint/TLS определяются [спецификацией exporter configuration](https://opentelemetry.io/docs/specs/otel/protocol/exporter/#configuration-options); owner sender JSON остаётся существующим контрактом инфраструктурного SDK.

## Подготовка

1. Подготовить раздельные server identities API и UI и существующие mTLS identities sender/runtime. API key — regular file `0600` либо `0640`, читаемый UID `10001` через существующий `AELEV_BSS_SECRET_GID`. UI key читается UID `101` через `AELEV_BSS_UI_TLS_SECRET_GID`. Каталоги монтируются read-only; отдельные ключи SQL/Kafka/OIDC/egress/telemetry не переиспользуются.
2. В public trust directory поместить `api-ca.crt` и `ui-ca.crt`, доступные реальным UID/GID UI, publisher и sender, с правом прохода каталогов. CA не является приватным ключом. Проверить доступ до старта. Server identity обновляется штатным владельческим renewal workflow с адресуемым restart; TLS verification не отключается.
3. Подготовить public configuration в новом каталоге, например:

```bash
python -m base_screening.operator_network \
  --api-url https://base-api.operator.example:18182 \
  --delivery-url https://delivery.operator.example:4318 \
  --observability ./observability \
  --output ./operator-configuration
```

Renderer принимает только literal HTTPS origins без credentials, path/query/fragment, переменных и config injection. Для API IP address требуется дополнительный `--api-server-name` с точным DNS SAN сертификата: адрес соединения сохраняется, DNS identity проверяется Nginx и Prometheus. Delivery Gateway проверяется по имени или IP SAN его URL существующим sender TLS. Готовые файлы не содержат ключей. Повтор с теми же bytes сохраняет файлы; иной адрес/содержимое требует нового каталога и явного workflow, а не тихой перезаписи.

4. Заполнить новые inputs из [.env.example](../.env.example). API сохраняет `AELEV_BSS_HTTP_PORT`; UI сохраняет `AELEV_BSS_UI_PUBLIC_PORT`, но full profile направляет его на TLS listener `8443`. Внутренний `8080` UI остаётся только локальной health-проверкой и наружу этим overlay не публикуется. У sender отдельные bind address/port, ingress остаётся mTLS. `AELEV_BSS_OTLP_HTTP_ENDPOINT` у каждой runtime-роли должен содержать достижимый опубликованный HTTPS endpoint sender, а не обязательный Docker alias. Все четыре направления sender используют заданный Delivery Gateway origin; paths, mTLS files, WAL/capacity/retry/retention и loopback `remote_write` внутри одного sender сохраняются.
5. Согласовать public UI/Swagger URLs, allowed origins, OIDC redirects и повышенную description revision. Module UUID, publication sequence и journal не сбрасываются. Publisher probes обязаны указывать точные `/readyz` API и `/healthz` UI по HTTPS с соответствующими CA; partial config даёт `UNKNOWN` без fallback. Redirects и environment proxies исключены. Publisher full profile не подменяет operator DNS локальными host overrides.
6. Включить `compose.yml` и `deployment/compose.operator-network.yml` в runtime configuration references общего [owner workflow](../../../../docs/api/platform-workflow.md). `depends_on` между этими четырьмя runtime-ролями сброшен; операция migrator выполняется и проверяется отдельно до API. Operation references выбирают только реально объявленные recipes. Сначала проверить весь compiled workflow, models, secret paths/groups и exact image/source bindings; затем запускать выбранные роли. Не выполнять общий `up`, который неявно включает triage/outbox.

Provisioning, browser PKCE/Keycloak, Platform UI publication и полная доставка телеметрии требуют собственных настоящих принимающих компонентов и receipts; этот overlay или standalone probe не подтверждают их admission. Прежние one-shot provision recipes и другие runtime-роли этим блоком не меняются. Limited profile использует HTTP только при явном `AELEV_BSS_ENVIRONMENT=local` для API; неполная server pair запрещена даже в local. Он не подтверждает полный режим.
