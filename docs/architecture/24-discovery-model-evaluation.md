# Оценка моделей Discovery

Вероятностное или экспертное вычисление находится за непрозрачным task provider соответствующей стадии. DRP закрепляет task schema, instruction digest, release digest, calibration evidence и admission независимо от API/UI/queue release, но не поставляет модель, движок, веса, provider adapter или prompts.

Тренировочные, настройочные и проверочные данные разделяются. Операторские решения могут создавать service-local training evidence только с явным происхождением; повторная обработка не создаёт дополнительного независимого доказательства.

Неизвестный ответ, timeout после возможной отправки, несовместимый schema output или отсутствие точного выпуска закрыто блокируют продвижение результата. Провайдерский протокол не становится межсервисным контрактом.

## Release identity

Каждый вычислительный выпуск закрепляет owner, task, image/artifact digest, instruction digest, input/output schema, limits и admission evidence. Семейство модели, движок, model/adapter digest и hardware profile являются закрытыми деталями поставщика и не входят в стабильный контракт DRP. Alias или mutable tag не является точной release identity.

Выпуски API, интерфейса, очереди и провайдера версионируются отдельно. Клиент каждого владельца обращается только к своему провайдеру по `GET /readyz` и `POST /v1/analyze`. При смене маршрута анализа клиент и образ провайдера развёртываются согласованно.

Владельческий admission хранится отдельно от неизменяемого provider descriptor и связывает его digest с точным image digest, проверенными release/quality/deployment reports, actor, сроком действия и областью качества. Advance ограничивает выдачу аренды точными `policy_ref`, Deep — текущим digest исследовательской инструкции. Provider self-attestation и `READY` не заменяют это решение. Формат и независимые обязанности runtime/deployment определены в [контракте](../api/model-compute.md#владельческий-допуск).

## Данные и оценка

Training, tuning, calibration и chronological holdout не пересекаются по причинно связанным материалам. Повтор одной страницы, snapshot или operator decision не создаёт дополнительного независимого evidence.

Оценка закрепляет corpus digest, selection procedure, seed, software release, hardware profile, metric definitions и raw result manifest. Средний score без class-specific error, abstention, calibration и regression boundaries недостаточен для admission.

## Operator evidence

Operator decision относится к точной service-local work identity и сохраняет actor, reason, source evidence и release context. Он может исправить либо отозвать решение, но не переписывает прежнюю запись и не становится автоматическим admission для другой стадии.

Deep сохраняет byte-exact исходные документы и ограниченные MIME-проекции в собственном PostgreSQL до inference. Завершённый результат связывает их с точным task input/response, instruction и владельческим admission. Проверка access points опирается на конкретный evidence document и наблюдённые в нём ссылки. Повтор сохранённого реального файла подтверждает транспорт и происхождение, но не заменяет живое публичное чтение, новую оценку качества, Kafka E2E или crash/reconciliation. Пределы и migration gate задаёт [DRP-ADR-0014](../adr/20261111-0014-deep-research-source-evidence.md).

## Failure semantics

Schema mismatch, non-finite score, missing provenance, unknown release и stale attestation дают fail-closed code. Timeout после возможного dispatch создаёт `UNKNOWN`/review и требует reconciliation по stable request id; blind retry с новым id запрещён.

Compute unavailability блокирует только работу, которой нужен этот module. API, UI, inbox, outbox и operator evidence остаются доступны при готовности их собственных dependencies.

## Переключение

Switch выполняется как `PAUSE` → drain leases → attest exact release → change owner configuration → bounded smoke → explicit `RESUME`. Старый artifact и rollback configuration сохраняются до подтверждения нового поколения.

## Нормативные ссылки

- [Контракт вычислительного модуля](../api/model-compute.md)
- [ADR-0141](../adr/20261016-0141-service-local-operator-training-data.md)
- [ADR-0150](../adr/20261019-0150-advance-readiness-deferred-learning-validation.md)
- [ADR-0167](../adr/20261028-0167-service-owned-replaceable-model-modules.md)
- [ADR-0169](../adr/20261028-0169-deep-screening-engine-neutral-compute-release.md)
- [DRP-ADR-0012](../adr/20261109-0012-opaque-compute-providers.md)
