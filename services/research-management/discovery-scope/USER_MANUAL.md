# Руководство оператора «Области исследования»

## Подготовка

Скопируйте `.env.example` в локальный `.env`, создайте отдельные каталоги секретов БД, рабочего Kafka-клиента, административной Kafka-задачи, status publisher и telemetry sender, затем подготовьте собственные OIDC-клиент Platform UI и mTLS-удостоверения доставки метрик. Runtime получает только публичные цепочки и конечные `sender`, `local-query`, `local-write` и `central-write` identities; закрытые ключи CA остаются у оператора и удостоверения соседних сервисов не переиспользуются. `.env` и секреты не добавляются в Git. Для локального PLAINTEXT-брокера каталоги Kafka остаются пустыми, но не заменяются фиктивными ключами.

Для новой установки оставьте `AELEV_DSC_EXISTING_VOLUMES_EXTERNAL=false`. При повторном подключении уже созданных владельческих томов задайте `true`; это использует те же физические имена и не создаёт пустую замену данным.

## Запуск

```sh
docker compose --env-file .env --profile provision run --rm discovery-scope-status-provision
docker compose --env-file .env --profile provision run --rm discovery-scope-telemetry-data-init
docker compose --env-file .env --profile provisioning build discovery-scope-topic-provisioner
docker compose --env-file .env --profile provisioning run --rm --no-deps discovery-scope-topic-provisioner
docker compose --env-file .env --profile ui config --quiet
docker compose --env-file .env --profile ui up -d --build
```

Интерфейс по умолчанию доступен на `http://127.0.0.1:18089`, API — на `http://127.0.0.1:18187`. Начальное состояние `INTERNET` не меняет прежний маршрут Discovery.

## Изменение настройки

Выберите режим, введите полный список целей по одной в строке и основание изменения. Целью может быть весь сайт `https://example.com/` или точное пространство общей платформы `https://t.me/world_economics_news`; путь сохраняется. Query и fragment запрещены, поскольку не образуют устойчивую область, credentials, IP literal и некорректные DNS-имена также отклоняются. Повтором считается только идентичная точная цель: два разных канала одного origin остаются двумя записями. Сохранение заменяет список целиком. В объединённом режиме запись направляется прямо в Deep Screening и перекрывает предыдущие решения только для своего `target_id`, не для соседних путей.

## Проверка

```sh
curl --fail http://127.0.0.1:18187/readyz
curl --fail http://127.0.0.1:18187/scope
```

Ненулевой `unpublished_events` допустим только кратковременно. Если outbox недоступен, команды остаются сохранёнными, но новое состояние нельзя считать доставленным в Deep Screening.
