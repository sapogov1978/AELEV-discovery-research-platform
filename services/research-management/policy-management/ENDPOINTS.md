# HTTP endpoints Policy Management

Этот документ описывает все HTTP endpoints Policy Management Service. Самостоятельный Swagger доступен на `/docs`, схема OpenAPI — на `/openapi.json`. Канонические правила версий, локализаций и Kafka-публикации определены [SPEC](SPEC.md), [архитектурой](../../../docs/architecture/25-policy-management.md) и [API-контрактом](../../../docs/api/policy-management.md).

## Доступ и общие правила

Полный [сетевой профиль](deployment/compose.operator-network.yml) публикует HTTPS API на явно выбранном endpoint; UI, probes и Prometheus проверяют CA/hostname. `/docs`, `/openapi.json`, авторизация и предметные пути сохраняются. HTTP без server identity разрешён только limited local compatibility; недоступная SQL по-прежнему даёт `/readyz` 503.

Swagger выполняет собственный Authorization Code с PKCE и не принимает token Platform UI. Чтение политик и работа с локализациями требуют `policy.operator` либо `policy.admin`; создание, замена, отзыв и активация политик требуют `policy.admin`. `/healthz`, `/readyz`, `/status`, `/metrics`, `/docs`, `/openapi.json` и локальные статические ресурсы Swagger доступны без bearer token внутри предусмотренной сетевой границы.

Политики неизменяемы: `PUT` создаёт новую версию вместо перезаписи, `DELETE` логически отзывает только допустимый черновик, активация не удаляет прежнюю историю. Обычные ошибки: `401` — нет действительного token, `403` — нет требуемой роли, `404` — версия/активная локализация отсутствует, `409` — конфликт жизненного цикла, `422` — тело не соответствует закрытой схеме, `503` — не настроена identity или недоступна собственная БД.

## Состояние и метрики

| Метод и путь | Доступ | Назначение и ответ |
|---|---|---|
| `GET /healthz` | без bearer token | Проверяет только живость API; возвращает `{"status":"ok"}`. |
| `GET /readyz` | без bearer token | Проверяет собственное хранилище; возвращает `200` и `{"status":"ready"}` либо `503`. |
| `GET /status` | без bearer token | Возвращает имя сервиса, состояние API и версию HTTP API. |
| `GET /metrics` | без bearer token, техническая сеть | Возвращает Prometheus exposition: политики и локализации по состояниям, строки перевода, outbox, повторы, ошибки и измеренное время исполнения переводов. |

## Политики

| Метод и путь | Доступ | Вход | Назначение и ответ |
|---|---|---|---|
| `GET /policies` | `policy.operator` или `policy.admin` | — | Возвращает все сохранённые версии в `items` и их `count`, включая неактивные состояния. |
| `GET /policies/{version}` | `policy.operator` или `policy.admin` | Целое `version>=1` | Возвращает точную неизменяемую версию; неизвестная версия даёт `404`. |
| `POST /policies` | `policy.admin` | JSON `{"definition": PolicyDefinition}` | Создаёт новую версию в состоянии черновика и возвращает `201`; конфликт содержимого или жизненного цикла даёт `409`. |
| `PUT /policies/{version}` | `policy.admin` | Целое `version>=1`; JSON `PolicyDefinition` | Создаёт новый неизменяемый черновик-преемник выбранной версии и возвращает `201`; исходная версия не переписывается. |
| `DELETE /policies/{version}` | `policy.admin` | Целое `version>=1` | Логически отзывает допустимый черновик, сохраняет аудит и возвращает `204`; активную или несовместимую версию отозвать нельзя (`409`). |
| `POST /policies/{version}/activate` | `policy.admin` | Целое `version>=1` | Атомарно активирует пригодную версию и публикует её через собственный outbox; возвращает актуальную запись либо `404`/`409`. |

`PolicyDefinition` нового черновика имеет только поля `title`, `description`, `source_language`, `positive_terms`, `negative_terms`, `target_actions`. Исходный язык обязан быть `en`; обе непустые группы терминов уникальны внутри себя и не пересекаются, непустые самостоятельные действия не повторяются, каждый список содержит не более 499 элементов, а общее число переводимых строк не превышает 1000. Лишние поля запрещены. Исторический точный GET может вернуть сохранённую v3-декларацию без `target_actions`; создать или заменить политику таким форматом нельзя.

## Локализации

| Метод и путь | Доступ | Вход | Назначение и ответ |
|---|---|---|---|
| `GET /localizations` | `policy.operator` или `policy.admin` | — | Возвращает все сохранённые локализации текущих и прежних попыток в `items` и их `count`. |
| `POST /localizations` | `policy.operator` или `policy.admin` | JSON `{"target_language":"<BCP-47-like tag>"}` | Ставит запрос локализации действующей политики и возвращает `202`; если активной политики нет — `404`, несовместимая текущая попытка — `409`. |
| `POST /localizations/{target_language}/retry` | `policy.operator` или `policy.admin` | Нормализуемый код языка в пути | Создаёт свежую попытку существующей локализации и возвращает `202`; не переписывает прежнюю попытку. Отсутствие локализации даёт `404`, конфликт состояния — `409`. |

## Служебные endpoints Swagger

| Метод и путь | Назначение |
|---|---|
| `GET /docs` | Локально поставляемый Swagger UI; сам получает access token через PKCE и общую SSO-сессию. |
| `GET /openapi.json` | Текущая схема OpenAPI. |
| `GET /docs/init.js` | Закреплённый bootstrap Swagger и PKCE; не является предметным API. |
| `GET /docs/assets/swagger-ui-bundle.js` | Локальный закреплённый JavaScript Swagger UI. |
| `GET /docs/assets/swagger-ui.css` | Локальные стили Swagger UI. |
