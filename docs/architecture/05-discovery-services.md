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

Нормализатор различает заголовок и RDATA логической DNS-записи: делегацию создаёт только фактический тип `NS`, а перечисления типов внутри NSEC3/RRSIG/TXT не создают адресов. Исправление разбора применяется к новым нормализациям; опубликованные данные исправляются обычным diff следующей настоящей ревизии, с сохранением истории и Kafka-границ владельцев.

Временный zone file содержит только фактически наблюдённые новые домены, точное происхождение, digest и срок применимости. Он проходит обычные проверки, revision ledger и Kafka publication; отдельного expert-to-base пути нет.

## Base Screening

Base Screening выполняет первый bounded public read через Public Egress Gateway, применяет literal Research Policy gate и сохраняет точный материал и evidence. Он не извлекает, не ставит в очередь и не приоритизирует ссылки.

Обработка frontier и публикация результата разделены устойчивыми owner-local состояниями. Успешное чтение не считается доставкой следующей стадии; ACK broker не считается устойчивым применением consumer.

## Advance Screening

Advance Screening оценивает материал собственной версией вычислительного модуля и сохраняет точные release digest, instruction digest, score, routing и calibration evidence. `ABSTAIN` либо неизвестный результат не становится принятием.

По [DRP-ADR-0017](../adr/20261124-0017-screening-capability-evidence-and-quality-feedback.md) Advance проверяет тематическую релевантность и наблюдаемую активность отдельно. Доказанное закрытие требует модельного `REJECT`, недостаточный материал об активности — `REVIEW`; старый год сам по себе не является закрытием. Цитаты относятся только к текущим документам. Ручные коррекции хранятся у своего владельца и передаются ограниченными примерами той же политики, не готовым решением текущего задания.

Operator review создаёт service-local immutable evidence. Отзыв точного принятия публикуется отдельно и запрещает позднему повтору вновь активировать downstream work.

## Deep Screening

По [DRP-ADR-0018](../adr/20261126-0018-incremental-deep-research.md) обход точной цели не имеет общего численного предела страниц, запросов или глубины. Сам Deep сохраняет frontier, ресурсные снимки и порции в своей PostgreSQL. Ограничения восьми документов и одного MiB относятся к одному запросу provider. Каждая завершённая порция атомарно продвигает собственный cursor и dispatch attempt без расходования failure budget; неизвестный исход по-прежнему блокирует повтор. Первая независимо проверенная модельная `SUITABLE` создаёт один пакет с явно неизвестной оставшейся областью. Исчерпание обхода без такого ответа оставляет owner `REVIEW`, без автоматического отрицательного вердикта или пакета. Новых межсервисных маршрутов и общего хранилища нет.

Deep Screening соединяет Advance acceptance только с точным активным Research Target. `target_id` включает path; допуск одного path не распространяется на sibling path того же origin.

Worker следует только ссылкам внутри допущенной границы и заданных limits. Результат содержит точные input refs, document digests, locations, logical-source candidates, guidance и package version. Новый домен превращается только во временный zone file.

Deep получает тематический снимок по точному PMS ref через собственную Kafka-проекцию до claim. V5 точки доступа доказывают SENSOR, ACTOR или обе возможности по текущим документам. ACTOR допускает содержательные косвенные данные официальной справки о конкретной операции; регистрация, ключи и проверка исполнения остаются последующему подключению. Вид основания и непроверенные условия указываются в доказательстве, без расширения origin/path или выдачи не полученного endpoint за собранную точку. Он не выполняет внешние операции и не выбирает шаблон Builder. Временный приёмочный single step может удержать уже законченный пакет до подтверждения его точных байтов; обычный режим не требует человеческой проверки. Отсутствие темы сохраняет очередь без web/infer.

USER target имеет отдельные Scope identity и тематическую PMS identity. Ограниченный `single_step --user-target` явно связывает exact job/URL с уже полученным immutable PMS snapshot; исходные Scope refs и wire-пакет сохраняются. Привязка неизменяема, публикация требует exact-byte hold, а обычный AS-only single step и worker не расширяют eligibility. USER-результаты учитываются отдельно от автоматического каскада. Schema13 требует согласованной замены собственных SQL-ролей Deep с сохранением очереди/UNKNOWN; другие владельцы и провайдер не мигрируют.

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
