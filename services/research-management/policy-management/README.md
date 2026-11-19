# Policy Management

Сервис управления тематической политикой: хранит версии декларации темы и целевых действий, их локализации и публикует активный снимок через Kafka.

Сервис остаётся самостоятельно запускаемой поставкой и одновременно включается без изменения runtime в физическую группу [«Управление исследованием»](../README.md) рядом с `discovery-scope`.

## Основные возможности

- Создание и выбор неизменяемых версий политики.
- Построчная локализация через сервис перевода.
- Приём запросов недостающих языков.
- Устойчивая публикация активного снимка.
- Самостоятельный UI с каталогом автоматически продлеваемого TLS, Swagger и панель Grafana.
- Единый `PlatformPage` и presentation CSS из SDK Platform UI `@aelev/operator-ui-kit` 0.1.4; предметные данные, сетки редактора и команды остаются внутри PMS.

## Запуск

Для независимого размещения API/UI/status/metrics добавлен явный [operator network profile](deployment/compose.operator-network.yml): HTTPS listener и проверяемые клиенты по published endpoints. [Подготовка](USER_MANUAL.md#операторский-сетевой-профиль) сохраняет отдельные PKI/OIDC/SQL/Kafka процессы. После сверки истории прогноз блока — 90–120 минут с проверками; наличие профиля не закрывает общую приёмку.

Для доставки Kafka credentials из операторского workspace доступен явный [владельческий профиль](deployment/compose.kafka-network.yml) вместе с `compose.yml`: две раздельные offline identity-preparer задачи устанавливают admin/runtime TLS-пары в собственные тома UID `10001` с ключами `0600`. Это тот же owner-local handoff, что в SQL-фазе; source keys, Kafka topics и stack не меняются. До реализации объявлены 30–45 минут и native replay/permission проверки; [границы](SPEC.md#подготовка-kafka-identity) сохраняют отдельный допуск полного workflow.

Мигратор использует собственный SQL/TLS client до настройки telemetry рабочих ролей. Это позволяет выполнить обязательную SQL-фазу установщика без подставных OTLP credentials; API и consumers сохраняют прежние проверки телеметрии. Прогноз поправки после воспроизведения canonical `migrate` — 10–15 минут плюс 10–15 минут на native build/SQL qualification; [основание](https://alembic.sqlalchemy.org/en/latest/api/commands.html#alembic.command.upgrade) и границы закреплены в SPEC.

Полный локальный и распределённый запуск SQL-ролей использует [клиентский HA/TLS-профиль](USER_MANUAL.md#сетевая-postgresql) с файловым multi-host DSN и собственным подготовленным клиентским удостоверением. Команда ниже относится к ограниченному quickstart.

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
