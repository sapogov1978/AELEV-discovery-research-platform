# Base: план независимого operator transport — 19 ноября 2026

Статус: предварительная проверка выполнена, реализация Base ещё не начата. Основание source — `f022e3a`; предыдущий [Zone workflow](zone-operator-network-20261119.md) завершён и имеет собственные bindings. Все шесть результатов [цели](production-ready-goal-20261119.md) открыты. Прогноз следующего блока — 3–5 часов с проверками; это не переносит суточный review с 11:42:27 UTC / 12:42:27 Europe/Belgrade.

## История и найденный пробел

Проверены CHANGELOG, текущие runtime/UI/status/Prometheus recipes, история DRP (`2a988d7`, `322fd65`, `0061d11`, `84cef33`) и точная история runtime исходного AELEV (`5edfe9d`, `90557b3`). Поиск прежних `ssl_certfile` и `ssl_certificate` в соответствующих runtime/UI paths не нашёл готовой реализации. Прежние egress, Kafka, policy-localization, SQL/schema, UI и delivery доказательства переиспользуются; они не подтверждают новый operator route.

Текущий API использует Uvicorn без server TLS. UI, probes и scrape обращаются к Docker aliases по HTTP. Sender слушает `0.0.0.0:4318`, но не публикует этот порт, а четыре `destinations` закреплены за `https://delivery:4318`; `extra_hosts` направляет `delivery` на текущий host. Publisher также получает локальные overrides `keycloak`/`host.docker.internal`. Поэтому scope охватывает четыре существующие роли и оба telemetry направления, без изменения доменной логики.

Принятый стек уже содержит FastAPI 0.141.1, Starlette 1.3.1 и Uvicorn 0.35.0. Dependencies, locks, base images/OS families, SQLite 3.53.4, runtime users и restart budgets сохраняются. Отдельный вопрос HTTP frameworks Scope/Deep этим планом не решается.

## План до реализации

| Действие и результат | Внутреннее основание | Официальное основание | Прогноз |
|---|---|---|---|
| Добавить server TLS в существующий API и самостоятельный HTTPS listener UI; сохранить limited local profile | [SPEC](../../services/discovery-engine/base-screening/SPEC.md), [API](../api/base-screening-admin.md), [runtime](../../services/discovery-engine/base-screening/src/base_screening/runtime.py) | [Uvicorn HTTPS](https://uvicorn.dev/settings/#https), [Python SSL context](https://docs.python.org/3.13/library/ssl.html#ssl.SSLContext.load_cert_chain) | 60–90 минут с unit checks |
| Добавить owner-local public config renderer и явный Compose profile для API/UI/status/scrape; сохранить API groups и отдельные identities | [ADR-0015](../adr/20261113-0015-independent-component-placement.md), [HTTP probes](../api/health-readiness.md), [Compose](../../services/discovery-engine/base-screening/compose.yml) | [Nginx verified upstream](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_ssl_verify), [Prometheus TLS](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#tls_config), [Compose merge](https://docs.docker.com/reference/compose-file/merge/) | 30–45 минут |
| Параметризовать published HTTPS ingest sender и его четыре destination URLs к Delivery Gateway; исключить обязательные local host overrides в полном profile | [sender config](../../services/discovery-engine/base-screening/observability/sender.local.json), [deployment](../../services/discovery-engine/base-screening/deployment/USER_MANUAL.md), [ADR-0015](../adr/20261113-0015-independent-component-placement.md) | [OTLP endpoint/TLS configuration](https://opentelemetry.io/docs/specs/otel/protocol/exporter/#configuration-options), [Compose ports](https://docs.docker.com/reference/compose-file/services/#ports) | 30–60 минут с проверкой существующего sender config contract до правки |
| Скомпилировать полный workflow до активации; затем проверить canonical API/UI, собственную SQL, auth/SSE, TLS failures, scrape, потерю/возврат и доступ к receiver | [workflow API](../api/platform-workflow.md), [API endpoints](../../services/discovery-engine/base-screening/ENDPOINTS.md), [Zone evidence](zone-operator-network-20261119.md) | [read-only bind](https://docs.docker.com/engine/storage/bind-mounts/#use-a-read-only-bind-mount), [Prometheus availability](https://prometheus.io/docs/concepts/jobs_instances/) | 60–90 минут native qualification |

Каждая строка проходит историю, совместную проверку scope, реализацию и зелёные проверки до следующей зависимой строки. При новом конфликте план уточняется до изменения; если за три подхода совместимый вариант не выбран, зависимая работа останавливается для интервью. Новые ограничения не скрываются под прежним PASS.

## Предварительная проверка конфликтов

1. Исторический ADR-0128 описывает co-located sender. Более поздний [ADR-0015](../adr/20261113-0015-independent-component-placement.md) требует независимости каждой runtime-роли. Полный режим использует явно опубликованный sender endpoint и явно выбранный Delivery Gateway; старые aliases остаются в limited profile. Loopback `remote_write` внутри одного sender/его встроенного Prometheus не является межролевым каналом и сохраняется.
2. `set $owner` в limited Nginx должен выполняться до `rewrite ... break`. [Nginx rewrite order](https://nginx.org/en/docs/http/ngx_http_rewrite_module.html#break) не допускает механического переноса `set` за `break`: default proxy snippet располагается до rewrite. Отдельно проверяется запуск limited UI при ещё отсутствующем API, чтобы не добавить startup DNS dependency.
3. API сохраняет существующий `AELEV_BSS_SECRET_GID`; второй совпадающий GID не добавляется. Новые server keys API/UI раздельны, SQL/Kafka/OIDC/telemetry identities не переиспользуются. До запросов проверяется доступ реального UID/GID к trust files, а не только root оператора.
4. Existing `AELEV_BSS_HTTP_PORT` и `AELEV_BSS_UI_PUBLIC_PORT` сохраняют назначение; новые bind/identity inputs явны. Public UI/Swagger URLs, allowed origins, OIDC redirects и description revision согласуются операторским site input. UUID, sequence и journals не сбрасываются.
5. Полный workflow разделяет operation и runtime configuration references по реально объявленным recipes. Автоматические `depends_on` не используются как межузловой DAG. До старта проверяются все refs, effective Compose, catalog IDs, secret paths/groups и отсутствие изменений соседних ролей.
6. Подготовка идёт в native Linux workspace, source mounts read-only; tests не исполняются с возможностью загрязнения frozen build input. Исходные источники и неуспешные attempts сохраняются, SQL fixture не пересоздаётся ради каждой ошибки HTTP-оснастки.
7. Auth проверяется на `/overview` либо `/delivery`, а не копируется из Zone. Base `/events` требует JWT и первым отдаёт `: connected`; он остаётся вне OpenAPI. Readiness/schema semantics, 503/Retry-After и отсутствие ложных нулей сохраняются.
8. UI final stage получает имя `runtime` для уже используемого named-target build procedure; [Docker named stages](https://docs.docker.com/build/building/multi-stage/#name-your-build-stages). Default image, pinned stack и frontend logic сохраняются.

## Критерий и границы следующего результата

Изменяется транспорт четырёх существующих ролей, без новых bounded contexts, domain messages, schemas, queue commands, egress grants или model dependencies. Все API/private storage операции остаются внутри владельца, доменное общение — Kafka-only. Canonical deployments и queues не переключаются; реальная зона и OpenAI здесь не запускаются.

Компонентный PASS требует настоящего canonical entrypoint с собственной SQL, current built images, корректного protected JWT/SSE contract, адресуемых HTTPS endpoints и отказов без verification bypass. Полная доставка в Delivery Gateway и публикация в Platform UI считаются подтверждёнными только при настоящих принимающих компонентах и их receipts. Если они не входят в ограниченный trial, соответствующие gates остаются открытыми: запуск процесса либо standalone probe не заменяет интеграцию.
