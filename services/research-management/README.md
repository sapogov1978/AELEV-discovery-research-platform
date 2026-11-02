# Управление исследованием

Физическая группа самостоятельных сервисов, задающих операторскую постановку исследования. `policy-management` определяет, что искать, а `discovery-scope` — где искать. Общего backend, базы, API, версии или канонического владельца у группы нет.

## Состав

- [Управление политикой](policy-management/README.md) — неизменяемые версии темы, целевых действий и локализаций;
- [Область исследования](discovery-scope/README.md) — режим полного интернета, пользовательского списка или их объединения.

## Запуск

После подготовки по [руководству](USER_MANUAL.md), из этого каталога:

```sh
docker compose --env-file .env --profile ui config --quiet
docker compose --env-file .env --profile ui up -d --no-build --pull never
```

Самостоятельные точки запуска обоих владельцев сохраняются. Общая композиция не активирует политику, не меняет область и не выполняет команды от имени оператора.

## Навигация

- [research-management.mmd](research-management.mmd) — кликабельная композиционная диаграмма группы.
- [SPEC.md](SPEC.md) — нормативные границы группы;
- [research-management.mmd](research-management.mmd) — физическая группа и независимые Kafka-выходы владельцев;
- [USER_MANUAL.md](USER_MANUAL.md) — подготовка, запуск, переход и откат;
- [test/](test/README.md) — проверки равенства общей и самостоятельных моделей;
- [index.md](index.md), [TASKS.md](TASKS.md), [CHANGELOG.md](CHANGELOG.md) — карта, задачи и история.
