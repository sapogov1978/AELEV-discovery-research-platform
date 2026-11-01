# Самостоятельные сервисы Discovery

`zone-ingestion`, `base-screening`, `advance-screening` и `deep-screening` являются самостоятельными владельцами. Каталог `services/discovery-engine` и его Compose только группируют их поставку и не создают общей БД, очереди, политики, API или владельца.

Zone Ingestion принимает точные файлы зон, ведёт их ревизии и публикует авторитетный frontier. Base Screening выполняет первое ограниченное чтение и буквальный фильтр. Advance Screening выполняет вероятностную оценку и передаёт только принятый материал. Deep Screening исследует точную цель, может переходить по ссылкам внутри допущенной границы и публикует Research Package.

Новый домен, найденный Deep Screening, не передаётся прямо в Base Screening. Он оформляется в неизменяемый временный файл зоны, проверяется Zone Ingestion и только затем поступает в обычный frontier.

## Границы владельцев

| Владелец | Каноническое состояние | Активный вход | Активный выход |
|---|---|---|---|
| Zone Ingestion | каталог зон, grants, ревизии, domain lifecycle, import/export и delivery history | IANA catalogue, точный zone file, `TemporaryZoneFileSubmitted` | delegation snapshot/delta/lifecycle |
| Base Screening | frontier, bounded read evidence, policy projection, jobs, decisions и outbox | delegation events, policy snapshots/localizations | `DiscoveryStageCommand` |
| Advance Screening | model releases, jobs, scores, abstentions, operator decisions и delivery history | `DiscoveryStageCommand` | accepted site либо revocation |
| Deep Screening | exact target admissions, jobs, documents, guidance, packages, revocations и outbox | Advance acceptance, Discovery Scope events | Research Package, revocation, temporary zone file |

Каждый владелец имеет собственные PostgreSQL migrations, Process Control revision, inbox/outbox, backup/restore, UI, telemetry и machine identity. Общая композиция не создаёт таблицы, которые принадлежат нескольким стадиям, и не передаёт одной стадии право менять состояние другой.

## Zone Ingestion

IANA используется только как каталог TLD. Адреса primary domains поступают из точных принятых zone files; внешний каталог, индекс или поисковый результат не подтверждает доменный адрес. Ревизия зоны неизменяема, а добавления, удаления и lifecycle transitions публикуются как события владельца.

Временный zone file содержит только фактически наблюдённые новые домены, точное происхождение, digest и срок применимости. Он проходит обычные проверки, revision ledger и Kafka publication; отдельного expert-to-base пути нет.

## Base Screening

Base Screening выполняет первый bounded public read через Public Egress Gateway, применяет literal Research Policy gate и сохраняет точный материал и evidence. Он не извлекает, не ставит в очередь и не приоритизирует ссылки.

Обработка frontier и публикация результата разделены устойчивыми owner-local состояниями. Успешное чтение не считается доставкой следующей стадии; ACK broker не считается устойчивым применением consumer.

## Advance Screening

Advance Screening оценивает материал собственной версией вычислительного модуля и сохраняет точные release digest, instruction digest, score, routing и calibration evidence. `ABSTAIN` либо неизвестный результат не становится принятием.

Operator review создаёт service-local immutable evidence. Отзыв точного принятия публикуется отдельно и запрещает позднему повтору вновь активировать downstream work.

## Deep Screening

Deep Screening соединяет Advance acceptance только с точным активным Research Target. `target_id` включает path; допуск одного path не распространяется на sibling path того же origin.

Worker следует только ссылкам внутри допущенной границы и заданных limits. Результат содержит точные input refs, document digests, locations, logical-source candidates, guidance и package version. Новый домен превращается только во временный zone file.

## Сбой и восстановление

Каждая стадия подтверждает Kafka offset только после собственной устойчивой транзакции. Точный повтор идемпотентен; конфликт байтов под той же event identity закрыто отклоняется. Tombstone и revocation применяются независимо от межтопикового порядка.

`PAUSE` прекращает новые leases и не стирает работу. Recovery не сбрасывает историю, generation или budget; новая Compose incarnation требует owner-local handoff и явного `RESUME` по ожидаемой revision.

## Нормативные ссылки

- [Контракт каскада](../api/discovery-cascade.md)
- [Контракт устойчивой доставки](../api/discovery-delivery.md)
- [ADR-0136](../adr/20261015-0136-base-screening-authoritative-frontier-only.md)
- [ADR-0152](../adr/20261019-0152-retire-discovery-registry-umbrella.md)
- [ADR-0168](../adr/20261028-0168-deep-screening-durable-sensor-surface-pipeline.md)
- [ADR-0177](../adr/20261029-0177-exact-research-target-and-logical-source-candidate.md)
