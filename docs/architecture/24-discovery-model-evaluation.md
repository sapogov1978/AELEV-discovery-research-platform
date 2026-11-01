# Оценка моделей Discovery

Вероятностные и экспертные модели являются владельческими вычислительными модулями соответствующей стадии. Точный выпуск, instruction digest, runtime, calibration evidence и hardware admission закрепляются независимо от API/UI/queue release.

Тренировочные, настройочные и проверочные данные разделяются. Операторские решения могут создавать service-local training evidence только с явным происхождением; повторная обработка не создаёт дополнительного независимого доказательства.

Неизвестный ответ, timeout после возможной отправки, несовместимый schema output или отсутствие точного выпуска закрыто блокируют продвижение результата. Провайдерский протокол не становится межсервисным контрактом.

## Release identity

Каждый вычислительный выпуск закрепляет owner, task, image/artifact digest, engine, model family, model digest, adapter digest, instruction digest, input/output schema, limits и hardware evidence. Alias или mutable tag не является точной release identity.

API/UI/queue release и compute release изменяются независимо. Connector владельца является единственным адаптером к `/v1/status` и `/v1/infer`; соседний сервис не вызывает compute module напрямую.

## Данные и оценка

Training, tuning, calibration и chronological holdout не пересекаются по причинно связанным материалам. Повтор одной страницы, snapshot или operator decision не создаёт дополнительного независимого evidence.

Оценка закрепляет corpus digest, selection procedure, seed, software release, hardware profile, metric definitions и raw result manifest. Средний score без class-specific error, abstention, calibration и regression boundaries недостаточен для admission.

## Operator evidence

Operator decision относится к точной service-local work identity и сохраняет actor, reason, source evidence и release context. Он может исправить либо отозвать решение, но не переписывает прежнюю запись и не становится автоматическим admission для другой стадии.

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
