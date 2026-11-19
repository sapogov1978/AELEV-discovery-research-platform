# Scope и Deep: выбор HTTP runtime до реализации

Статус: вариант 3 (ASGI-унификация) согласован владельцем «ок, делай» 19 ноября 2026 в 12:54:53 UTC по [суточному review](goal-review-20261119.md). Код, зависимости и locks Scope/Deep этим документальным уточнением не меняются. После завершённого Platform UI network block начинается отдельный preimplementation scope [шестипунктной цели](production-ready-goal-20261119.md); прогноз обоих owners сохраняется 6–8 часов. Согласование повторно не запрашивается, следующий суточный review — 20 ноября 12:54:53 UTC.

## История и подтверждённый состав

Проверены текущие CHANGELOG и histories до `f87b673`, исходные Scope commits `98e6d00`/`0061d11`, текущие API histories `6ea3136`/`322fd65` и package manifests. Прежней ASGI-миграции этих двух API либо HTTPS operator listener не найдено. Compute HTTPS Deep — другой интерфейс; он не закрывает operator API.

| Owner API | Текущий runtime | Источник |
|---|---|---|
| PMS | FastAPI / Uvicorn | [manifest](../../services/research-management/policy-management/pyproject.toml), [runtime](../../services/research-management/policy-management/src/policy_management/runtime.py) |
| Zone | FastAPI / Uvicorn | [manifest](../../services/discovery-engine/zone-ingestion/pyproject.toml) |
| Base | FastAPI / Uvicorn | [manifest](../../services/discovery-engine/base-screening/pyproject.toml) |
| Advance | FastAPI / Uvicorn | [manifest](../../services/discovery-engine/advance-screening/pyproject.toml) |
| Scope | `BaseHTTPRequestHandler` / `ThreadingHTTPServer`, HTTP | [API](../../services/research-management/discovery-scope/src/discovery_scope/api.py), [manifest](../../services/research-management/discovery-scope/pyproject.toml) |
| Deep | `BaseHTTPRequestHandler` / `ThreadingHTTPServer`, HTTP | [API](../../services/discovery-engine/deep-screening/src/deep_screening/api.py), [manifest](../../services/discovery-engine/deep-screening/pyproject.toml) |

Официальная [документация Python 3.13](https://docs.python.org/3.13/library/http.server.html) прямо не рекомендует `http.server` для production и указывает на базовые security checks. Это рекомендация, не доказательство конкретной CVE или безусловный запрет custom handlers. В текущих двух API нет отдельного bounded server implementation, которое документированно снимает этот вопрос. Добавить TLS и на этом объявить production-ready допуск было бы недостаточно.

## Рассмотренные подходы и конфликты

1. **Сохранить сервер и добавить TLS.** Использует [Python SSLContext](https://docs.python.org/3.13/library/ssl.html#ssl.SSLContext.wrap_socket), сохраняет зависимости. Но потребует отдельного обоснования HTTP parsing, framing, ограничений потоков/соединений и медленных клиентов. Один TLS-тест не закрывает эту работу. Вариант не выбран как достаточное решение общего допуска.
2. **Добавить отдельный обязательный proxy перед прежним HTTP API.** Сам по себе не защищает HTTP leg до удалённого backend; обязательное соседство proxy/API противоречит принятой независимости ролей. Bundling нескольких процессов изменяет deployment boundary и не решает автоматически вопросы parser/limits. Без отдельного архитектурного решения этот вариант не выбран. Основание — [ADR-0015](../adr/20261113-0015-independent-component-placement.md); [Nginx upstream TLS](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_ssl_verify) по-прежнему нужен для удалённого backend.
3. **Перенести HTTP-слой на существующий ASGI-каркас остальных четырёх владельцев.** Предпочтительный вариант: FastAPI `0.141.1`, Starlette `1.3.1`, Uvicorn `0.35.0`, затем тот же независимый HTTPS/UI/probe/scrape контракт, что у PMS. [FastAPI deployment](https://fastapi.tiangolo.com/deployment/manually/#asgi-servers) описывает ASGI server, [Uvicorn](https://uvicorn.dev/settings/#https) — TLS и [resource limits](https://uvicorn.dev/settings/#resource-limits). Это расширяет runtime dependency manifests и locks Scope/Deep, включая транзитивные зависимости; совместимость и security admission новых артефактов ещё не доказаны.

В [CONVENTIONS](../../CONVENTIONS.md) закреплено: “dependency lines remain pinned unless a reviewed compatibility change explicitly replaces them.” Документ требует compatibility review, а не сам по себе отдельную пользовательскую кнопку approval. На интервью вынесен существенный выбор реализации в сочетании с прежним требованием владельца сохранять согласованный стек. Три подхода разобраны; зависимые HTTP/dependency правки приостановлены до выбора, в соответствии с пользовательским правилом.

## Конкретный scope согласованного варианта

- Добавить только перечисленные framework pins и зафиксировать их совместимые transitives отдельно в каждом owner lock. Python 3.13.7, OS/base image families, Poetry, PostgreSQL, Kafka, provider contracts и их lifecycle сохраняются. Новые сборки/SBOM/security gates обязательны; один факт использования версий PMS не является допуском новых образов.
- Scope: перенести `GET /healthz`, `/readyz`, `/scope`, `/internal/statusz`, `/metrics` и `PUT /scope`. Сохранить status codes и JSON/error envelopes, canonical probe bodies, audience/role, actor из подписанного `sub`, command idempotency, 4 MiB limit, SQL schema/outbox и Kafka events. Не добавлять автоматически публичные Swagger/OpenAPI endpoints, которых сейчас нет в контракте.
- Deep: сохранить protected `/overview`, `/surfaces`, `/model/status`, `/compute-submissions`, job submission/details/command routes и `/processes/worker/commands`; технические health/readiness/metrics/model projection остаются отдельными. Сохранить actor, revision/idempotency, reconciliation conflict codes и запрет автоматического `RESUME`. Domain/research logic и opaque compute adapter не переписываются.
- Проверить отдельно существующий Deep `/readyz`, который сейчас отвечает 200 без повторной SQL-проверки. Новый readiness должен подтверждать собственное хранилище по принятому full-runtime контракту, отдельно от доступности модели и активности worker. Сбой SQL не должен превращаться в ложную готовность.
- Сохранить owner-private credentials и отдельные inputs каждой роли. API HTTPS, Nginx upstream с проверкой CA/identity, publisher probes и Prometheus используют явные routed endpoints; IP origin учитывает уже доказанное ограничение Nginx/DNS identity. Поведение limited local compatibility задаётся явно.
- До реализации сверить текущие tests и существующие native SQL/Kafka/reconciliation evidence. Повторно использовать доказанное, добавить только недостающие contract/security/regression cases. После реализации — native owner suites и настоящий HTTPS route/negative/replay прогон; затем точные bindings, CHANGELOG, graph, commit. Рабочее переключение и canonical queues отдельны от такого выпуска.

## Согласованный прогноз

| Блок | Оценка |
|---|---|
| Scope API, pins/lock, parity и HTTPS profile | 2–3 часа |
| Deep API, pins/lock, reconciliation/readiness parity и HTTPS profile | 3–4 часа |
| Совместная проверка catalog/границ, native evidence и упаковка результатов | 1 час |

Итого ориентир 6–8 часов, с остановкой зависимой реализации при новом неразрешённом конфликте. Это прогноз двух HTTP owners, не срок достижения всех шести результатов. Вариант сохранения `http.server` потребует отдельного плана hardening/security qualification; заранее обещать ему тот же срок нельзя.
