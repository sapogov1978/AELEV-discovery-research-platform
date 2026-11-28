# Zone Ingestion

`python -m zone_ingestion.kafka_permissions --principal 'User:EXACT_SUBJECT_DN' --topic-admin-principal 'User:EXACT_ADMIN_SUBJECT_DN' --reader-principal 'User:EXACT_READER_SUBJECT_DN' [--consumer-group EXACT_GROUP]` только печатает JSON-массив native `kafka-acls.sh` arguments. Группа временных зон использует `AELEV_ZIS_TEMPORARY_ZONE_GROUP_ID` с обычным fallback. Отдельный reader только читает собственные topics; исполняет декларацию отдельно оператор Kafka.

Сервис получения и обработки доменных зон: каталог TLD из IANA, разрешённые файлы ICANN CZDS и временные zone files экспертной стадии.

Делегации извлекаются только из фактических `NS` RR после разбора логических записей, TTL/class, продолжений, кавычек и комментариев. `NS` внутри DNSSEC bitmap, подписи или текстового поля не создаёт адрес и не увеличивает rejected. Сохранённые опубликованные ревизии остаются неизменяемыми при исправлении парсера; подробности и официальные RFC приведены в [SPEC.md](SPEC.md#нормализация-и-diff).

## Основные возможности

- Загрузка и нормализация ревизий зон.
- Вычисление добавлений, удалений и жизненного цикла доменов.
- Устойчивая публикация изменений в Kafka.
- Управление зонами и процессами через собственные API и UI.
- Резервирование и собственное наблюдение.

## Запуск

После [подготовки](USER_MANUAL.md#настройка-запуск-и-остановка), из этого каталога:

```sh
docker compose --env-file .env --profile ui up -d --build \
  zone-ingestion-database-identity-preparer zone-ingestion-migrator zone-ingestion-topic-provisioner \
  zone-ingestion-api zone-ingestion-publisher zone-ingestion-temporary-zone-consumer \
  zone-ingestion-ui zone-ingestion-operator-ingress zone-ingestion-status-publisher
```

Новая standalone-установка по умолчанию использует `AELEV_ZIS_COMPOSE_PROJECT=drp-zone-ingestion` и `AELEV_ZIS_EXISTING_VOLUMES_EXTERNAL=false`; подключение прежних томов допускается только как отдельная подтверждённая миграция.

Worker включается отдельно после проверки CZDS-допуска по руководству. Ручной выбор зон сохраняется. Общий запуск стадий — в [Discovery Engine](../README.md#запуск).

## Навигация

- [architecture.mmd](architecture.mmd) — диаграмма границы, компонентов и основных потоков владельца.
- [src/](src/), [ui/](ui/README.md) — backend и интерфейс.
- [deployment/](deployment/README.md), [secrets/](secrets/README.md) — развёртывание и описание секретов.
- [USER_MANUAL.md](USER_MANUAL.md), [SPEC.md](SPEC.md), [ENDPOINTS.md](ENDPOINTS.md) — эксплуатация, правила и HTTP API.
- [test/](test/), [index.md](index.md), [TASKS.md](TASKS.md), [CHANGELOG.md](CHANGELOG.md) — проверки, карта, готовность и история.
