# Трассируемость архитектуры

Эта таблица связывает ключевое исполняемое поведение с владельцем, отдельными ADR, нормативным контрактом, исполняемым schema/code artifact и проверкой. Полная machine-readable запись находится в [traceability.json](traceability.json) и проверяется `tools/check_architecture_traceability.py`.

| Поведение | Владелец | ADR | Контракт | Исполняемый артефакт | Проверка |
|---|---|---|---|---|---|
| Только Kafka для предметного обмена и durable handling | Все функциональные сервисы | ADR-0001, ADR-0005, ADR-0091 | `internal-events`, `discovery-delivery` | Base Screening AsyncAPI/manifest | Base/Advance contract tests |
| Авторитетный domain frontier и обычный путь временного zone file | Zone Ingestion | ADR-0048, ADR-0136 | `discovery-cascade`, `zone-ingestion-admin` | Zone Ingestion AsyncAPI/schema | temporary-zone и lifecycle tests |
| Первое bounded read без link frontier | Base Screening | ADR-0129, ADR-0130, ADR-0135 | `base-screening-admin`, `discovery-cascade` | Base Screening event schemas | policy-gate и contract tests |
| Нейтральное принятие и отзыв сайта | Advance Screening | ADR-0140, ADR-0142, ADR-0149 | `discovery-cascade`, `model-compute` | Advance AsyncAPI/event schemas | delivery и two-block acceptance |
| Exact target без разрешения sibling path | Discovery Scope | ADR-0172, ADR-0177 | `discovery-cascade`, `internal-events` | Scope и Deep contract code | Scope/Deep contract tests |
| Durable Deep package/outbox и compute boundary | Deep Screening | ADR-0168, ADR-0169, ADR-0179 | `discovery-cascade`, `model-compute` | Deep contracts и migrations | pipeline/model connector tests |
| Immutable policy и полная localization attempt | Policy Management | ADR-0121, ADR-0124, ADR-0127 | `policy-management`, `translation` | PMS v4 schema/contract code | PMS contract/Kafka tests |
| Consumer-agnostic translation | Translator | ADR-0096, ADR-0109, ADR-0124 | `translation`, `internal-events` | Translator contract/settings code | operator/provider tests |
| Controlled public egress и exact workload identity | Public Egress Gateway | ADR-0114, ADR-0154 | `workload-identity`, `grpc` | Gateway app/spec | gateway/authorization tests |
| Owner-injected UI без передачи token/commands | Platform UI и владельцы | ADR-0101, ADR-0105, ADR-0161 | `platform-ui-injection`, `platform-ui-modules` | UI kit/client publisher | authority/presentation tests |
| Owner-local canonical storage и durable technical journals | Каждый владелец | ADR-0042, ADR-0115 | `discovery-delivery`, `telemetry` | outbox/repository code | outbox/recovery tests |
| Bounded recovery без сброса истории и скрытого resume | Recovery controller и владелец | ADR-0148, ADR-0155, ADR-0171 | `health-readiness`, `telemetry` | recovery implementations | recovery evidence |

ADR в этой таблице являются ссылками через [полный реестр](../adr/INDEX.md), а не заменяются общей ссылкой на него. В service documentation каждая ссылка ведёт непосредственно к конкретному ADR-файлу.
