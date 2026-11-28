# Канонические ссылки на архитектурные решения DRP

Исторические ADR сохраняют исходные номера и не переименовываются. Чтобы одинаковые числовые номера product-local и унаследованных решений не были неоднозначными, ссылки на решения самостоятельного продукта используют пространство `DRP-ADR-NNNN`, а ссылки вида `ADR-NNNN` без префикса относятся к исходной исторической серии. Это правило ссылок не изменяет содержание или статус принятых ADR.

## Решения самостоятельного продукта

- `DRP-ADR-0001` — [граница продукта](20261101-0001-standalone-product-boundary.md)
- `DRP-ADR-0002` — [Kafka-only domain transport](20261101-0002-kafka-only-domain-transport.md)
- `DRP-ADR-0003` — [независимые владельцы стадий](20261101-0003-independent-discovery-stage-owners.md)
- `DRP-ADR-0004` — [авторитетное происхождение доменов](20261101-0004-authoritative-domain-provenance.md)
- `DRP-ADR-0005` — [группа Research Management](20261101-0005-research-management-composition.md)
- `DRP-ADR-0006` — [владельческие хранилища](20261101-0006-owner-storage-and-durable-delivery.md)
- `DRP-ADR-0007` — [владельческий UI и identity](20261101-0007-owner-ui-and-identity.md)
- `DRP-ADR-0008` — [вычислительные модули](20261101-0008-owner-compute-modules.md)
- `DRP-ADR-0009` — [порядок навигации](20261102-0009-functional-navigation-sequence.md)
- `DRP-ADR-0010` — [локальный quickstart](20261102-0010-local-product-quickstart.md)
- `DRP-ADR-0011` — [независимая инфраструктурная зависимость](20261105-0011-independent-infrastructure-dependency.md)
- `DRP-ADR-0012` — [непрозрачные поставщики вычислительных задач](20261109-0012-opaque-compute-providers.md)
- `DRP-ADR-0013` — [исходящая сеть и секрет compute provider](20261109-0013-opaque-provider-runtime-egress.md)
- `DRP-ADR-0014` — [исходные документы и доказательства Deep](20261111-0014-deep-research-source-evidence.md)
- `DRP-ADR-0015` — [независимое физическое размещение компонентов и реплик](20261113-0015-independent-component-placement.md)
- `DRP-ADR-0016` — [владельческая mTLS без SPIRE](20261124-0016-owner-managed-mtls-without-spire.md)
- `DRP-ADR-0017` — [доказательства возможностей и ручные коррекции Advance/Deep](20261124-0017-screening-capability-evidence-and-quality-feedback.md)
- `DRP-ADR-0018` — [исследование Deep без общего лимита страниц](20261126-0018-incremental-deep-research.md)
- `INFRA-ADR-0001` — [проекция решения владельца инфраструктуры](20261105-0001-independent-infrastructure-product.md); канонический источник закреплён в реестре происхождения.

## Основной маршрут чтения

Для первичного архитектурного review достаточно product-local решений выше и следующих исходных решений: [ADR-0017](20260803-0017-zero-trust-and-operational-security.md), [ADR-0042](20260825-0042-storage-by-workload-and-context.md), [ADR-0048](20260831-0048-authoritative-domain-address-provenance.md), [ADR-0082](20261007-0082-self-contained-service-delivery.md), [ADR-0104](20261010-0104-owner-contained-compose-recipes.md), [ADR-0115](20261012-0115-owner-local-embedded-sqlite.md), [ADR-0136](20261015-0136-base-screening-authoritative-frontier-only.md), [ADR-0148](20261018-0148-bounded-local-infrastructure-recovery.md), [ADR-0152](20261019-0152-retire-discovery-registry-umbrella.md), [DRP-ADR-0016](20261124-0016-owner-managed-mtls-without-spire.md), [ADR-0166](20261027-0166-owner-declared-certificate-lifecycle.md), [ADR-0170](20261028-0170-uniform-owner-compute-station-entry.md), [ADR-0171](20261028-0171-recovery-resume-and-compose-handoff.md) и [ADR-0176](20261029-0176-research-management-composition.md). Полный неизменяемый реестр и supersedence остаются в [INDEX](INDEX.md).

- `INFRA-ADR-0002` — [имя репозитория и исходники в корне](20261106-0002-infrastructure-repository-layout.md); проекция решения владельца инфраструктуры.
