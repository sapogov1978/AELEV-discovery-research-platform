# Каскад Discovery

Каскад состоит из последовательности `zone-ingestion -> base-screening -> advance-screening -> deep-screening`. Между стадиями используются только Kafka-события из [контракта](../api/discovery-cascade.md).

Zone Ingestion является единственным источником рабочего frontier доменов. Base Screening выполняет первое ограниченное чтение, проверяет буквальные условия Research Policy и не извлекает ссылки. Advance Screening оценивает принятый материал вероятностной моделью и публикует положительный либо отозванный результат. Deep Screening исследует только точную допущенную цель и публикует версионированный Research Package.

Discovery Scope может приоритизировать только идентичный `target_id`; приоритет не распространяется на соседний путь того же origin. Новое независимое пространство не присоединяется скрыто к текущей цели.

Каждая стадия имеет собственную очередь, leases, outbox, delivery history, pause/resume revision и восстановление. Ни одна стадия не является координатором чужой очереди.

Base Screening удерживает сущность в своей входящей очереди, пока точная локализация политики для наблюдённого языка не имеет `READY`. Отсутствие перевода, `PARTIAL` или отказ не разрешают передачу в Advance. Kafka-публикация готовой локализации возвращает сущность к базовой проверке, сохраняя ручной `REJECT` и паузу обработки; она не создаёт обходной переход следующей стадии.

## Последовательность событий

```mermaid
sequenceDiagram
    participant ZI as Zone Ingestion
    participant BS as Base Screening
    participant AS as Advance Screening
    participant DS as Deep Screening
    participant RS as Discovery Scope
    participant OUT as External consumer
    ZI->>BS: DomainDelegationSnapshot/Delta
    BS->>AS: DiscoveryStageCommand
    AS->>DS: AdvanceScreeningSiteAccepted
    RS->>DS: Exact target admission/mode
    DS->>OUT: Research Package
    DS-->>ZI: TemporaryZoneFileSubmitted
```

Событие каждой стрелки сохраняется и применяется независимо. Диаграмма показывает причинную последовательность, но не общий transaction и не право upstream-владельца управлять downstream queue.

## Идентичности и guards

`zone_revision` и `delegation_guard` закрепляют точную запись Zone Ingestion, из которой возник frontier. Позднее удаление домена либо новая revision создают lifecycle event; прежняя работа не переписывается, но несовместимое продвижение блокируется.

`frontier_id` идентифицирует work item Base Screening, `site_id` — точный normalised site identity, `acceptance_id` — решение Advance, `target_id` — точный URL с path, `package_id + package_version` — неизменяемый результат Deep. Один идентификатор не подменяет другой.

`policy_ref` является SHA-256 канонического policy definition. Внутренняя числовая revision Policy Management не проходит через каскад и не даёт consumer права менять policy lifecycle.

## Отзывы и поздние события

Advance revocation, scope revocation и package revocation являются отдельными immutable events. Consumer сохраняет tombstone до применения возможного позднего исходного события. Более новая admission не удаляет прежний package и создаёт новую lineage.

Между topics нет общего порядка. Deep Screening удерживает работу до получения совместимых exact target, acceptance и policy references; неизвестная или конфликтующая комбинация закрыто остаётся в quarantine/review.

## Устойчивая доставка

Каждый publisher хранит exact bytes до broker ACK. На границах, где требуется доказательство устойчивого приёма, receiver после local commit публикует delivery acknowledgement. Replay сохраняет исходные bytes и timestamps.

Отсутствующий downstream consumer не меняет решение upstream и не разрешает удаление outbox. Queue depth, oldest age, attempts и delivery state принадлежат конкретному владельцу и не агрегируются в общий coordinator state.

## Temporary zone path

Deep Screening формирует временный zone file только для нового домена, фактически наблюдённого в ссылке из допущенного материала. Файл содержит canonical domain list, provenance, snapshot reference, digest и immutable identity.

Zone Ingestion проверяет syntax, public suffix, duplication, grant mode и provenance, затем создаёт обычную revision и события. Base Screening не отличает прошедший этот путь временный файл от другого принятого owner input по правам доступа.

## Failure semantics

Invalid schema, provenance, identity, size или generation не подтверждаются и не становятся предметным отрицательным решением. Повторяемый transport failure оставляет сообщение доступным для retry; non-retryable contract failure помещается в bounded quarantine с безопасным code.

Timeout после возможной отправки compute request создаёт unknown/review state. Он не разрешает новый identifier для той же работы и не создаёт положительный пакет без reconciliation.

## Нормативные ссылки

- [Полный контракт каскада](../api/discovery-cascade.md)
- [Каталог событий](../api/internal-events.md)
- [ADR-0078](../adr/20261005-0078-asynchronous-discovery-cascade.md)
- [ADR-0080](../adr/20261006-0080-filter-only-discovery-cascade.md)
- [ADR-0081](../adr/20261006-0081-durable-discovery-delivery.md)
- [ADR-0172](../adr/20261028-0172-discovery-scope-and-deep-operator-admission.md)
