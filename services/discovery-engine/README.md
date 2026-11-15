# Discovery Engine

Группа самостоятельных сервисов обнаружения и отсева сайтов с общим Docker Compose. Общего backend или хранилища нет: каждый сервис сохраняет свои данные и Kafka-контракты.

## Состав и возможности

- [Zone Ingestion](zone-ingestion/README.md) — получение зон и публикация делегаций.
- [Base Screening](base-screening/README.md) — первое чтение и детерминированный отсев.
- [Advance Screening](advance-screening/README.md) — оценка сайта через непрозрачного вычислительного поставщика и решения оператора.
- [Deep Screening](deep-screening/README.md) — устойчивый отбор точных целей, операторские директивы для модельного обогащения, кандидаты логических источников и отдельный заменяемый вычислительный модуль.

Операторскую постановку «что и где исследовать» совместно запускает отдельная физическая группа [«Управление исследованием»](../research-management/README.md); её Kafka-события остаются входами владельцев каскада.

## Запуск

После подготовки по [руководству](USER_MANUAL.md), из этого каталога:

```sh
docker compose config --quiet
docker compose up -d --no-build --pull never
```

Запуск не включает автоматически обработку Advance. Переход с самостоятельных установок требует сохранного переноса по руководству.

## Навигация

- [discovery-engine.mmd](discovery-engine.mmd) — кликабельная композиционная диаграмма стадий.
- [compose.yml](compose.yml) — общая композиция.
- [USER_MANUAL.md](USER_MANUAL.md), [SPEC.md](SPEC.md) — запуск и границы группы.
- [test/](test/README.md) — проверки.
- [index.md](index.md), [STATS.md](STATS.md), [TASKS.md](TASKS.md), [CHANGELOG.md](CHANGELOG.md) — карта, статистика, задачи и история.
