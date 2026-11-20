# Область исследования

Для полного prepared workflow доступен opt-in `deployment/compose.operator-identities.yml`: отдельные offline задачи доставляют API/UI TLS-пары из operator-owned inputs в volumes своей инкарнации с runtime UID и `0600`. [Контракт и предварительная проверка совместимости](../../../docs/audit/operator-identity-delivery-plan-20261120.md). Старые профили не переключаются; полный runtime/admission проверяется отдельно.

Самостоятельный сервис владеет режимом исследования и версионированным пользовательским списком точных целей. Цель может быть корнем сайта или адресом пространства внутри общей платформы; путь сохраняется, а origin хранится отдельно как техническая граница. Команды и история находятся в собственной PostgreSQL, изменения передаются Deep Screening исключительно через Kafka.

Сервис остаётся самостоятельно запускаемой поставкой и одновременно включается без изменения runtime в физическую группу [«Управление исследованием»](../README.md) рядом с `policy-management`; Discovery Engine его больше не запускает.

Доступны режимы `INTERNET`, `USER_LIST` и `INTERNET_AND_USER_LIST`. В объединённом режиме событие пользовательского допуска содержит `override_previous_stages=true`: Deep Screening выбирает его раньше результата Advance Screening только для идентичного `target_id`, не распространяя решение на соседние пути того же origin.

## Компоненты

Операторский API использует собственный ASGI app factory с закреплённым FastAPI/Starlette/Uvicorn. HTTP-compatible local profile остаётся явным; вне `AELEV_DSC_ENVIRONMENT=local` сервер требует отдельные `AELEV_DSC_API_TLS_CERT_FILE` / `AELEV_DSC_API_TLS_KEY_FILE` с regular private key `0600` для UID 10001. Отдельный [operator network profile](USER_MANUAL.md) задаёт HTTPS origins/SNI, role keys и ресурсы инкарнации. [Native component report](../../../docs/audit/scope-operator-network-20261119.md) подтверждает 121 host/native tests и 21 runtime check; общий запуск, SSO и release admission остаются отдельными. Swagger автоматически не добавляется.

Финальная стадия собственного Dockerfile имеет имя `runtime`: закреплённый owner-build использует `--target runtime`. Обычная сборка без target выбирает ту же финальную стадию. [Именованные стадии Docker](https://docs.docker.com/build/building/multi-stage/) не меняют base digest, зависимости, UID, entrypoint или содержимое поставки.

Полный локальный и распределённый запуск SQL-ролей описан в [сетевом TLS-профиле](USER_MANUAL.md#сетевая-postgresql); PostgreSQL и каждая роль могут размещаться независимо.

- `discovery-scope-api` — чтение снимка и идемпотентная команда замены режима/списка;
- `discovery-scope-outbox` — доставка сохранённых событий в Kafka;
- `discovery-scope-topic-provisioner` — отдельная deployment-задача подготовки только трёх собственных topics с отдельным административным удостоверением;
- `discovery-scope-ui` — собственный операторский интерфейс;
- `discovery-scope-oidc-provision` — одноразовая владельческая настройка публичного PKCE-клиента, точной audience и операторской роли;
- `discovery-scope-status-publisher` — инъекция интерфейса и состояния в Platform UI;
- `discovery-scope-database` — каноническая owner-local PostgreSQL.

Все постоянные роли имеют явный допуск к общему ограниченному восстановлению. Outbox проверяет схему при каждом подключении, переживает краткую недоступность PostgreSQL в owner-local цикле и отдельно доказывает живость свежим heartbeat-файлом того же процесса в собственном tmpfs без зависимости от API и повторного тяжёлого импорта; при совместном запуске группа не получает право запускать или восстанавливать роль вместо владельца.

Нормативное поведение задано в [SPEC.md](SPEC.md), эксплуатация — в [USER_MANUAL.md](USER_MANUAL.md), точная цель и её отличие от origin — в [ADR-0177](../../../docs/adr/20261029-0177-exact-research-target-and-logical-source-candidate.md), физическая композиция — в [ADR-0176](../../../docs/adr/20261029-0176-research-management-composition.md).

Открытый операторский интерфейс обновляет снимок раз в час, как Policy Management; первое чтение и перечитывание после сохранения выполняются сразу.

UI самостоятельно получает access token через общий realm Keycloak и собственный публичный клиент `discovery-scope-ui`; Platform UI не передаёт ему свой token. API принимает чтение и изменение `/scope` только с точной audience `discovery-scope` и ролью `discovery.scope.operator`, а actor аудита берёт из подписанного `sub`.

## Навигация

- [architecture.mmd](architecture.mmd) — диаграмма границы, компонентов и основных потоков владельца.
- [SPEC.md](SPEC.md), [USER_MANUAL.md](USER_MANUAL.md) — нормативное поведение и эксплуатация.
