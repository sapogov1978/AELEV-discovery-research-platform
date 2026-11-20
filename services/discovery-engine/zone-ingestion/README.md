# Zone Ingestion

Для независимо размещаемой инкарнации доступен opt-in `deployment/compose.instance-resources.yml`: собственные client bridges создаются на назначенном узле, внешние peer endpoints сохраняются. [Границы и правила](SPEC.md).

Для полного prepared workflow доступен opt-in `deployment/compose.operator-identities.yml`: отдельные offline задачи доставляют API/UI TLS-пары из operator-owned inputs в volumes своей инкарнации с runtime UID и `0600`. [Контракт и предварительная проверка совместимости](../../../docs/audit/operator-identity-delivery-plan-20261120.md). Старые профили не переключаются; полный runtime/admission проверяется отдельно.

Сервис получения и обработки доменных зон: каталог TLD из IANA, разрешённые файлы ICANN CZDS и временные zone files экспертной стадии.

## Основные возможности

- Загрузка и нормализация ревизий зон.
- Вычисление добавлений, удалений и жизненного цикла доменов.
- Устойчивая публикация изменений в Kafka.
- Управление зонами и процессами через собственные API и UI.
- Резервирование и собственное наблюдение.

## Запуск

Для независимо размещаемого sender дополнительно выбирается [telemetry network profile](deployment/USER_MANUAL.md#независимый-telemetry-sender): published mTLS4318 и private per-instance Delivery origin. Он сохраняет прежний operator-network HTTPS scrape и обе старые модели.

Для независимого размещения API/UI/ingress/status/metrics применяется [operator network profile](deployment/compose.operator-network.yml) с HTTPS, раздельными identities и проверяемыми published endpoints. [Подготовка](USER_MANUAL.md#операторский-сетевой-профиль) сохраняет limited local запуск. До изменения проверены история и worker-egress E2E; прогноз — 60–90 минут на code/checks и 60–90 минут на native canonical route proof.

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
