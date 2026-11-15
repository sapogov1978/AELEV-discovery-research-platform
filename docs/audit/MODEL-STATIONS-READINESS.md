# Готовность непрозрачных вычислительных поставщиков

Проверка от 2026-11-09 после принятия [ADR-0012](../adr/20261109-0012-opaque-compute-providers.md). DRP больше не поставляет каталоги `models/*`, веса, model ID, семейства, prompts, provider credentials или реализации inference/training. Advance Screening и Deep Screening получают только владельческий контракт задания, статус возможности, точный `release_digest` и защищённый endpoint готового black-box image. Translator и его вычислительный поставщик принадлежат внешней зависимости `AELEV-platform-infrastructure`, а не этому репозиторию.

| Владелец | Граница DRP | Что ещё требуется для эксплуатационного допуска |
|---|---|---|
| Advance Screening | Provider-neutral compute request/result/status и station lifecycle `doctor → prepare → start → status`; реализация и модель находятся внутри поставщика | Immutable image digest, совместимые capabilities, отдельные mTLS identities, проверка ресурсов, bounded live inference/training и подтверждённый `release_digest` |
| Deep Screening | Provider-neutral task `SENSOR_SURFACE`, возможность `INFERENCE`, endpoint и ожидаемый `release_digest`; нет локального/удалённого режима модели | Immutable image digest, отдельные mTLS identities, provider quota внутри black box, bounded live inference и проверка неоднозначного timeout без скрытого повтора |
| Translator | Используется как инфраструктурная capability по контракту внешнего репозитория; DRP не владеет его runtime или моделью | Допуск выполняется в `AELEV-platform-infrastructure` и не подменяется локальной проверкой DRP |

## Подтверждено в репозитории

- quickstart не запускает и не собирает compute/model и Translator queue роли;
- Advance и Deep не содержат provider credentials, весов или конкретных model/runtime implementations;
- смена выпуска сохраняет owner-local очередь и требует отдельной операторской последовательности `PAUSE → zero active leases → stop old provider → admit exact digest → start/READY → explicit RESUME`;
- UI честно показывает `NOT_CONFIGURED`, `UNREACHABLE`, `STOPPED` или другой подтверждённый blocker без выдачи API/БД/Kafka за отказ модели;
- совместимость исторических полей `model`, `/model/status` и `model-selection.json` сохраняется как контракт данных и API, но не возвращает реализацию модели в сервис.

## Внешние gates

Исходников недостаточно для заявления production readiness. Для каждого установленного поставщика нужны точный подписанный image digest, архитектура станции, CA и конечные identities, provider access/quota внутри black box, проверка реальных ресурсов, ограниченное live-испытание, восстановление после timeout/рестарта и доказательство, что ни station lifecycle, ни recovery автоматически не выполняют `RESUME`. До этого compute остаётся `NOT_CONFIGURED` или `BLOCKED`, а сохранённые очереди не расходуются.
