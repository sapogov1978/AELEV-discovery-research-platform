# Advance Screening

`python -m advance_screening.kafka_permissions --principal 'User:EXACT_SUBJECT_DN' --topic-admin-principal 'User:EXACT_ADMIN_SUBJECT_DN'` только печатает JSON-массив native `kafka-acls.sh` arguments. Декларация повторяет scopes обычных intake/publication/durable-delivery и их точные группы; исполняет её отдельно оператор Kafka.

Владельческая проверка `python -m advance_screening.single_step --check-only` читает только собственное управление worker и действующие аренды/шаги, без provider construction, infer или изменения очереди. Небезопасный прежний `RUNNING` возвращает ненулевой код; проверка не выполняет `PAUSE`. Для ограниченной обработки используется прежний `single_step --request-id UUID --job-id EXACT_JOB_ID` при сохранённом `PAUSED`.

Самостоятельный этап Discovery, который получает кандидатов Base Screening через Kafka, собирает ограниченный публичный материал и принимает владельческое решение о передаче сайта в Deep Screening. Физическая группа Discovery Engine не является общим владельцем данных, модели или backend.

## Возможности

- Собственные Kafka intake/outbox, PostgreSQL, очередь, Process Control, API и UI.
- Ограждённая аренда задания, точный pause/resume и сохранение истории попыток.
- Собственный журнал POST и удержание неопределённых отправок до явного разбора оператором через API/UI с неизменяемым аудитом; разрешение повтора не включает Process Control.
- Чтение дополнительных публичных страниц только через Public Egress Gateway.
- Ручное решение оператора независимо от доступности вычислителя.
- Непрозрачный compute provider для task `SITE_RELEVANCE`.
- Каноническая реализация provider выпускается отдельно в [`sapogov1978/AELEV-advance-screening-provider`](https://github.com/sapogov1978/AELEV-advance-screening-provider); DRP передаёт image только generic secret mount и отдельную egress-сеть, не model ID или prompt.

По [ADR-0012](../../../docs/adr/20261109-0012-opaque-compute-providers.md) модель, веса, движок, prompts, provider SDK, model lock и обучение не входят в DRP. Owner runtime собирает материал и проверяет границы доказательства; отдельно поставляемый immutable image получает только task input и возвращает `ACCEPT`, `REJECT` или `REVIEW`. Соединитель принимает выпуск только при точном owner, task, digest, свежести и capability `INFERENCE`.

По [DRP-ADR-0017](../../../docs/adr/20261124-0017-screening-capability-evidence-and-quality-feedback.md) новый вызов требует semantic descriptor v2. Модель оценивает активность отдельно от темы: доказанное закрытие → `REJECT`, неизвестная активность → `REVIEW`. Цитаты проверяются по текущим документам; старая дата сама по себе не означает закрытие. `python -m advance_screening.quality_feedback` записывает или отзывает собственные ручные коррекции с точной политикой и сохранённым model input. До четырёх действующих примеров направляют последующий вызов без обучения и принудительного исхода.

Обработка первоначально `PAUSED`. Отсутствующий, недопущенный или недоступный provider не останавливает API, UI, intake и outbox и не разрешает `RESUME`. Station запускает только точный `name@sha256:...`, запрещает provider overrides и никогда не включает очередь.

Владелец отдельно закрепляет `owner-admission.json`, его SHA-256 и image digest. Descriptor поставщика не выдаёт допуск. Решение ограничено проверенными `policy_ref`; задания других политик остаются без аренды и не расходуют попытки. Формат, срок действия и требования к evidence описаны в [контракте admission](../../../docs/api/model-compute.md#владельческий-допуск).

```sh
docker compose --env-file .env --profile runtime --profile ui up -d --build
```

Подготовка core описана в [USER_MANUAL.md](USER_MANUAL.md), compute provider — в [compute-runtime/README.md](compute-runtime/README.md). Контракты и гарантии находятся в [SPEC.md](SPEC.md).

Автоматическая владельческая доставка в отдельный UID использует опциональные `AELEV_ASC_COMPUTE_TLS_VOLUME` в station env и `AELEV_ASC_COMPUTE_CLIENT_TLS_VOLUME` с `AELEV_ASC_COMPUTE_CLIENT_COMPOSE_FILE=./deployment/compose.compute-client.volume.yml` у клиента. Private key, прежняя immutable policy и явные lifecycle settings подготавливаются один раз; существующий renewal delivery меняет только public leaf/CA/report, оба runtime видят volume read-only. Имена volume, report и certificate IDs остаются явными владельческими bindings. Порядок стандартного полного запуска находится в [full-runtime](../../../docs/operations/full-runtime.md).

HTTPS к непрозрачному провайдеру использует существующий `pem-files-v1` по [ADR-0016](../../../docs/adr/20261124-0016-owner-managed-mtls-without-spire.md): неизменяемую пятичленную identity-policy, отдельные клиентскую и серверную identities, проверку CA, hostname, назначения, пары ключ/leaf и точного URI SAN до HTTP. Перед каждым соединением проверяются действующие PEM и явно объявленная квитанция автоматического сопровождения; обновление leaf/CA перечитывается без рестарта. Отсутствующая, отрицательная, чужая или устаревшая квитанция закрыто блокирует вызов, включая production. Client root не содержит API-ключа провайдера.

Настройки сопровождения передаются явно: `AELEV_ASC_COMPUTE_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG` содержит абсолютный путь внутри read-only client root. JSON имеет ровно `{consumer_owner, report, certificates}`, где `report` — объявленный абсолютный путь к публичной квитанции, а `certificates` — полный набор владельческих идентификаторов и абсолютных leaf-путей. Общего имени файла или certificate id нет. Требуются `ready`, `renewal_healthy`, совпадение consumer_owner, checked_at не старше 180 секунд, не будущий конечный last_success_at, фактические SHA-256/expiry и запас leaf/CA более 30 дней. Прежний формат отчёта сохраняется; настройки и identity-policy неизменяемы, а отчёт и leaf обновляются оператором владельца. Подробности — [ADR-0016](../../../docs/adr/20261124-0016-owner-managed-mtls-without-spire.md).
