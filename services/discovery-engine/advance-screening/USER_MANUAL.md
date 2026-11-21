# Руководство оператора Advance Screening

## Текущее состояние

Core-сервис и вычислитель запускаются раздельно. После обновления worker остаётся `PAUSED`; запуск provider station не означает `RESUME`. Существующие PostgreSQL, Kafka offsets, очередь, operator history, secrets и volumes сохраняются.

## Подготовка core

Для явной привязки HTTPS hostname к назначенному IP provider добавьте `deployment/compose.compute-client.hosts.yml` последним после всех остальных overlays и заполните `AELEV_ASC_COMPUTE_DNS_NAME` / `AELEV_ASC_COMPUTE_NODE_ADDRESS` в ignored env своей инкарнации. URL, опубликованный порт, mapping и `dns_names` запроса provider SVID должны соответствовать одному placement; [порядок и проверки](deployment/README.md#явный-ip-маршрут-провайдера). TLS, policy, admission и пауза очереди сохраняются. Без выбора файла новые inputs не нужны.

1. Скопируйте `.env.example` в локальный `.env` и заполните owner-local PostgreSQL, Kafka, OIDC, telemetry, status и Public Egress Gateway параметры.
2. Положите `provider-release.json` в закрытый владельческий каталог `AELEV_ASC_MODEL_ROOT` (например, `runtime/provider-releases`) и укажите точный `AELEV_ASC_MODEL_DIGEST`.
3. Положите рядом отдельный read-only `owner-admission.json` по [контракту допуска](../../../docs/api/model-compute.md#владельческий-допуск): точные image/release digests, проверенные release/quality/deployment reports и список разрешённых `policy_refs`. Закрепите его SHA-256 в `AELEV_ASC_COMPUTE_ADMISSION_DIGEST` и image digest в `AELEV_ASC_COMPUTE_IMAGE_DIGEST`; штатный recipe монтирует каталог read-only в `/run/model`. Готовность `/v1/status` сама не выдаёт допуск.
4. Для production задайте `AELEV_ASC_COMPUTE_ENDPOINT=https://...` и доставьте отдельную control identity по [руководству станции](compute-runtime/README.md). Native SVID volume и immutable policy подключаются только worker; PEM-файлы допустимы в явном local/test режиме.
5. Запустите migrations, intake/outbox/API/UI. Worker можно запустить при `PAUSED`: без готового provider и допуска он не выдаёт аренды.

Собственный egress-каталог и его файлы должны принадлежать настроенной группе `AELEV_ASC_SECRET_GID`: каталог `0750`, private key `0640`, публичные сертификаты и grant `0644`. Задавайте группу явно при подготовке, включая публичный leaf-файл: автоматическое продление сохраняет его группу, поэтому унаследованная недоступная оператору группа может блокировать атомарную замену. До запуска очереди проверьте чтение из контейнера под штатным UID/GID, ограниченный GET, запрет приватного адреса и принудительное same-key продление с новым TLS-соединением без рестарта. Незавершённый audit intent сначала требует операторской сверки фактических файлов; история не удаляется и не переписывается.

Публичные отчёты клиента и общего шлюза доставляются независимо: `AELEV_ASC_EGRESS_STATUS_ROOT` содержит клиентский `status.json`, `AELEV_ASC_EGRESS_SERVER_STATUS_ROOT` — серверный `server-status.json`. API монтирует оба минимальных публичных каталога только для чтения; ключи, approval и audit оператора туда не входят. По умолчанию server root совпадает с client root для совместимости прежней установки. Вне Compose путь серверного отчёта задаёт `AELEV_ASC_EGRESS_SERVER_STATUS_FILE`, иначе используется соседний `server-status.json`. Оба отчёта независимо проверяются на свежесть и срок; отсутствие настроенного серверного файла не заменяется другим отчётом и сохраняет отрицательный показатель готовности egress. Атомарное обновление отчёта видно без рестарта благодаря directory mount.

```sh
docker compose --env-file .env --profile runtime --profile ui up -d --build
```

## Подготовка provider

Следуйте [compute-runtime/README.md](compute-runtime/README.md). Нужны exact image digest, серверная mTLS identity, принятые resource limits и ограниченный live-test. DRP не принимает model ID, provider API key, weights или training parameters.

## Проверка

Проверьте по порядку:

1. `/healthz` и `/readyz` core.
2. `/model/status`: owner `advance-screening`, task `SITE_RELEVANCE`, capability `INFERENCE`, точный digest и свежий статус.
3. Queue depth и отсутствие активной аренды до включения.
4. Один ограниченный single-step при сохранённом `PAUSED`.
5. Kafka outbox/ACK и отсутствие раскрытия provider details.

Только после отдельного решения оператора разрешена команда `RESUME` с точной ожидаемой revision. Никакой install/start provider не даёт такого полномочия.

## Остановка и замена

Для смены provider release: `PAUSE` с текущей revision, дождитесь нуля активных аренд, остановите точный provider, замените digest/descriptor, выполните `doctor` и bounded live-test. Старый provider, очередь и данные не удаляйте. Повторное `RESUME` — отдельное решение.
