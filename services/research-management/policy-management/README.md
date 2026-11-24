# Policy Management

В полном локальном профиле Kafka TLS выбирается через `compose.selected.yml` и `AELEV_PMS_KAFKA_COMPOSE_FILE=./deployment/compose.kafka-network.yml`. Собственные admin/runtime источники и external volumes объявляются отдельно; обычный трёхфайловый preparer сохраняет точные CA/key и готовит10001:10001/0700/0600, после чего existing renewal delivery атомарно обновляет public leaf/report в целом read-only runtime volume. SQL/password интерфейс и telemetry не меняются; management/default selector сохраняет прежние sources. Порядок automatic init, точных binding labels и native ACL описан в [full-runtime](../../../docs/operations/full-runtime.md).

Сервис управления тематической политикой: хранит версии декларации темы и целевых действий, их локализации и публикует активный снимок через Kafka.

Сервис остаётся самостоятельно запускаемой поставкой и одновременно включается без изменения runtime в физическую группу [«Управление исследованием»](../README.md) рядом с `discovery-scope`.

Штатный topic provisioner объявляет текущие три v4 и прежние три v3 PMS topics с одинаковым закреплённым владельческим профилем. Совместимые потребители могут подписываться на оба семейства сразу; отсутствующая прежняя версия создаётся до запуска потребителей. Существующие topics только проверяются без Alter/Delete. Topics `translation.*` остаются собственностью Translator; PMS получает лишь точные права чтения результатов обеих поддерживаемых версий.

`python -m policy_management.kafka_permissions --principal 'User:EXACT_SUBJECT_DN' --topic-admin-principal 'User:EXACT_ADMIN_SUBJECT_DN' --localization-group EXACT_GROUP --translation-group EXACT_GROUP` только печатает JSON-массив аргументов стандартного `kafka-acls.sh`. Привязки задаёт deployment-владелец по фактическим сертификатам и настройкам групп; команды исполняет оператор Kafka отдельно. Topic-admin получает Create/Describe/DescribeConfigs лишь на шесть собственных topics; приложение — точные Read/Write/Describe и группы согласно своим подпискам, плюс IdempotentWrite для существующего producer. Wildcard, Alter/Delete и cluster-admin не выдаются; чтение `translation.results.v1` включено явно.

## Основные возможности

- Создание и выбор неизменяемых версий политики.
- Построчная локализация через сервис перевода.
- Приём запросов недостающих языков.
- Устойчивая публикация активного снимка.
- Самостоятельный UI с каталогом автоматически продлеваемого TLS, Swagger и панель Grafana.
- Единый `PlatformPage` и presentation CSS из SDK Platform UI `@aelev/operator-ui-kit` 0.1.4; предметные данные, сетки редактора и команды остаются внутри PMS.

## Запуск

После подготовки по [руководству](USER_MANUAL.md), из каталога сервиса:

```sh
docker compose --env-file .env --profile ui up -d
```

Самостоятельный UI по умолчанию: <http://127.0.0.1:18088/>. Обновление и восстановление описаны в руководстве.

## Навигация

- [architecture.mmd](architecture.mmd) — диаграмма границы, компонентов и основных потоков владельца.
- [src/](src/), [ui/](ui/) — backend и интерфейс.
- [USER_MANUAL.md](USER_MANUAL.md) — действия оператора.
- [SPEC.md](SPEC.md), [ENDPOINTS.md](ENDPOINTS.md) — правила и HTTP API.
- [tests/](tests/), [secrets/](secrets/README.md) — проверки и описание секретов.
- [index.md](index.md), [TASKS.md](TASKS.md), [CHANGELOG.md](CHANGELOG.md) — карта, готовность и история.
