# Advance Screening

Для явного маршрута к независимо размещённому compute provider доступен opt-in [compute-client hosts profile](deployment/compose.compute-client.hosts.yml). Он связывает hostname HTTPS URL с выделенным IP узла только в worker; TLS/SVID/admission сохраняются. Выбирайте файл последним после operator-network; [входы и порядок](deployment/README.md#явный-ip-маршрут-провайдера).

Для независимо размещаемой инкарнации доступен opt-in `deployment/compose.instance-resources.yml`: собственные client bridges создаются на назначенном узле, внешние peer endpoints сохраняются. [Границы и правила](SPEC.md).

Для полного prepared workflow доступен opt-in `deployment/compose.operator-identities.yml`: отдельные offline задачи доставляют API/UI TLS-пары из operator-owned inputs в volumes своей инкарнации с runtime UID и `0600`. [Контракт и предварительная проверка совместимости](../../../docs/audit/operator-identity-delivery-plan-20261120.md). Старые профили не переключаются; полный runtime/admission проверяется отдельно.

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

Обработка первоначально `PAUSED`. Отсутствующий, недопущенный или недоступный provider не останавливает API, UI, intake и outbox и не разрешает `RESUME`. Station запускает только точный `name@sha256:...`, запрещает provider overrides и никогда не включает очередь.

Владелец отдельно закрепляет `owner-admission.json`, его SHA-256 и image digest. Descriptor поставщика не выдаёт допуск. Решение ограничено проверенными `policy_ref`; задания других политик остаются без аренды и не расходуют попытки. Формат, срок действия и требования к evidence описаны в [контракте admission](../../../docs/api/model-compute.md#владельческий-допуск).

```sh
docker compose --env-file .env --profile runtime --profile ui up -d --build
```

Подготовка core описана в [USER_MANUAL.md](USER_MANUAL.md), compute provider — в [compute-runtime/README.md](compute-runtime/README.md). Контракты и гарантии находятся в [SPEC.md](SPEC.md).

Независимое размещение operator/telemetry-ролей использует [operator-network profile](deployment/operator-network.md) с явными HTTPS/mTLS endpoints; обычный ограниченный локальный запуск сохраняется.

HTTPS к отдельному провайдеру использует собственную immutable identity-policy и свежий SPIRE SVID перед каждым запросом; точная identity сервера проверяется до HTTP. Ротация leaf/CA не требует рестарта. Отсутствующие credentials дают диагностическое состояние; настройка и local/test PEM описаны в [общем контракте](../../../docs/api/model-compute.md#состояние).
