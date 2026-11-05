# Advance Screening

Продвинутый отсев сайтов: получает материал Base Screening через Kafka, дополняет его текстом других страниц и сравнивает сайт с тематической политикой с помощью Qwen3-8B.

## Основные возможности

- Бинарный прогноз по сайту и оценка соответствия тематике.
- Собственная очередь неопределённых случаев для оператора.
- Ручное принятие или отсев и публикация принятых сайтов в Kafka.
- Цикл LoRA по собственным решениям оператора с проверкой и откатом.
- API, самостоятельный UI, наблюдение и fail-closed управление очередью: включение доступно только при готовом отдельном вычислителе.

API и ручные решения доступны без запущенной модели. Собственный status publisher показывает вычислительную модель отдельным компонентом: подтверждённые остановка, отсутствие конфигурации и ресурсная блокировка дают отрицательное состояние, а потеря связи остаётся неизвестной и не называется остановкой. Реальная проверка 8B-обучения отложена как `TODO_MVP_ASC_LORA_REAL_VALIDATION`; ограничения — в [TASKS](TASKS.md).

## Запуск

После [подготовки](USER_MANUAL.md#подготовка), из этого каталога:

```sh
cp .env.example .env
docker compose --env-file .env config --quiet
docker compose --env-file .env build advance-screening-api advance-screening-ui
docker compose --env-file .env --profile ui --profile runtime up -d
```

Начальная обработка — `PAUSED`. Собственный status publisher независимо публикует кнопку и состояние в Platform UI; в локальном профиле он использует только объявленные маршруты к Platform UI и опубликованному Identity ingress, тогда как API сохраняет внутренний JWKS-адрес. Модель устанавливается отдельно через [host-runtime](host-runtime/README.md), в том числе на другом компьютере; контейнерные installer/compute во всех средах принимаются только как точные `name@sha256:<digest>`, а нативная Metal-ветвь использует закреплённые digests модели, движка, адаптера и поколения. Standalone local/test identity по умолчанию принадлежит trust domain `drp.local`; значение площадки в утверждённом плане имеет приоритет. Постоянный контейнер вычислителя сохраняет совместимое техническое имя `aelev_discovery_engine_advance_screening_compute_runtime`, контейнеры и Compose-проекты двух SPIRE Agent также используют прежний технический префикс и не содержат UUID, но этот префикс не является trust identity, а точный идентификатор установки остаётся в SPIFFE URI, метках и собственных ресурсах. Общий запуск стадий — в [Discovery Engine](../README.md#запуск).

Исправление установленного образа API/status publisher выпускается отдельным sealed installation generation через `host-runtime/asc_host_release.py`; временные Compose overlays и изменение старого рецепта на месте не являются поддерживаемым способом обновления.

## Навигация

- [architecture.mmd](architecture.mmd) — диаграмма границы, компонентов и основных потоков владельца.
- [src/](src/), [ui/](ui/README.md) — backend и интерфейс.
- [deployment/](deployment/README.md), [host-runtime/](host-runtime/README.md), [models/](models/README.md) — развёртывание и модель.
- [training-runtime/](training-runtime/README.md), [cuda-training-runtime/](cuda-training-runtime/README.md) — обучение на Mac и NVIDIA.
- [observability/](observability/README.md), [test/](test/) — наблюдение и проверки.
- [USER_MANUAL.md](USER_MANUAL.md) — установка и работа оператора.
- [SPEC.md](SPEC.md), [ENDPOINTS.md](ENDPOINTS.md) — правила и HTTP API.
- [index.md](index.md), [TASKS.md](TASKS.md), [CHANGELOG.md](CHANGELOG.md) — карта, ограничения и история.
