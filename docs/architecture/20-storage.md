# Хранилища

Каждый функциональный сервис владеет собственной PostgreSQL-базой, миграциями, backup/restore и проверкой целостности. Объектные данные находятся в владельческих buckets MinIO. Другие сервисы не получают прямой SQL или object-storage доступ к каноническому состоянию владельца.

SQLite разрешён только для owner-local технических журналов, checkpoints, caches, sequences и single-node infrastructure metadata. Durable journals используют WAL, `synchronous=FULL`, проверяемое восстановление и не размещаются на общей сетевой файловой системе.

Kafka является журналом обмена, но не заменяет каноническое хранилище владельца или его backup. Offset подтверждается только после устойчивой локальной транзакции.

## PostgreSQL

Policy Management и Discovery Scope поставляют собственные `deployment/compose.database-network.yml` только для SQL-клиентов существующего инфраструктурного HA-кластера. Полный локальный и распределённый режимы используют тот же multi-host DSN с опубликованными endpoint/port, `verify-full` и `target_session_attrs=read-write`; выбор writable узла выполняет libpq. Физические SQL/TLS, quorum и fencing принадлежат инфраструктуре; логическая база, credentials, migrations и canonical data — своему функциональному владельцу. Четыре клиентских файла подготавливаются отдельно для каждой инкарнации без общего межузлового диска. Одиночные management quickstart-БД явно исключены из полного каталога scope label, а их TLS-фикстуры не являются production-серверами. Порядок описан в [руководстве PMS](../../services/research-management/policy-management/USER_MANUAL.md#сетевая-postgresql) и [руководстве Scope](../../services/research-management/discovery-scope/USER_MANUAL.md#сетевая-postgresql).

PostgreSQL хранит server-side domain state, distributed leases, inbox/outbox, process revisions и immutable operator history. Владелец поставляет migrations, exact head readiness, database identity, backup и restore verification. Соседний сервис не получает SQL role в эту базу.

Миграция является частью release владельца и выполняется отдельной ролью до допуска runtime. Readiness закрыто блокируется при несовпадении migration head; автоматическое исправление schema рабочим процессом запрещено.

## MinIO

MinIO хранит owner-local immutable objects, snapshots, model artifacts и evidence packages. Bucket identity, policy, retention и replication объявляются владельцем. Ссылка на объект содержит digest и не даёт consumer права list, overwrite или delete.

Объектная реплика не заменяет PostgreSQL metadata и наоборот. Восстановление проверяет соответствие manifest, digest, object generation и канонической записи владельца.

## SQLite

SQLite допустим для технических journals, delivery checkpoints, publisher heartbeat, local cache, sequence и single-node infrastructure metadata одного владельца. Он не хранит общий frontier, shared queue, operator domain decision или чужую проекцию.

Durable journal использует WAL, `synchronous=FULL`, owner marker, schema version и проверяемый backup/restore. Восстановление сохраняет exact payload, digest, acknowledgement, tombstone и sequence boundaries. Network filesystem для такого журнала запрещена без отдельного принятого решения.

## Inbox, outbox и offsets

Publisher сначала сохраняет exact bytes, digest, topic, key и generation в своей транзакции, затем отправляет Kafka. Неоднозначность между broker ACK и local mark разрешает только повтор тех же байтов.

Consumer сохраняет raw envelope либо quarantine reason до подтверждения offset. Предметный результат, inbox identity и offset checkpoint фиксируются одной owner-local транзакцией либо протоколом с эквивалентным доказательством.

## Backup и восстановление

Backup включает канонические таблицы, inbox/outbox, migrations, sequences, tombstones, process revisions, owner guards и manifest внешних объектов. Restore считается завершённым только после проверки invariants, exact hashes и отсутствия второго writer.

Удаление истории, переименование volume либо пересоздание empty database не является восстановлением. Новый runtime не получает `RESUME`, пока владелец не подтвердил точную restored generation и совместимость release.

## Нормативные ссылки

- [ADR-0042](../adr/20260825-0042-storage-by-workload-and-context.md)
- [ADR-0081](../adr/20261006-0081-durable-discovery-delivery.md)
- [ADR-0098](../adr/20261009-0098-clustered-infrastructure-postgresql.md)
- [ADR-0115](../adr/20261012-0115-owner-local-embedded-sqlite.md)
- [Контракт доставки](../api/discovery-delivery.md)
